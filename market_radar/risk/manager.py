"""Motor de riesgo: dimensionamiento por distancia al stop, límites de cartera y cortacircuitos.

El 1 % es la PÉRDIDA MÁXIMA ESTIMADA hasta el stop (incluye comisiones y slippage), no margen ni apalancamiento.
Todo dato ausente o no finito BLOQUEA (nunca se asume un valor). Parámetros experimentales y configurables.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Dict, List, Optional, Sequence, Union

from ..domain.models import Instrument

DAY_MS = 86_400_000


class RiskError(ValueError):
    pass


@dataclass(frozen=True)
class RiskParams:
    risk_per_trade: float = 0.01              # fracción del patrimonio disponible perdida si salta el stop
    taker_fee_bps: float = 5.0                # supuesto de presupuesto (no observado)
    slippage_bps: float = 2.0                 # supuesto de presupuesto (no observado), por cada lado
    rr: float = 2.0
    max_open_positions: int = 3
    max_total_notional_x: float = 3.0         # exposición nocional total / patrimonio
    max_position_notional_x: float = 2.0      # nocional de una posición / patrimonio
    leverage: int = 5                         # solo determina el margen requerido; NO el riesgo
    max_stop_pct: float = 0.05                # stops más lejanos que esto se rechazan
    min_stop_ticks: int = 3
    max_daily_loss_pct: float = 0.03
    pause_after_consecutive_losses: int = 3
    pause_duration_ms: int = 6 * 3_600_000
    unresolved_grace_ms: int = 60_000         # espera mínima antes de dar por inexistente una orden ambigua

    def __post_init__(self) -> None:
        if not 0 < self.risk_per_trade <= 0.01:
            raise RiskError("risk_per_trade debe estar en (0, 0.01]")
        if min(self.taker_fee_bps, self.slippage_bps) < 0 or self.rr <= 0 or self.leverage < 1:
            raise RiskError("parámetros de coste/rr/apalancamiento inválidos")
        if self.max_open_positions < 1 or self.max_total_notional_x <= 0 or self.max_position_notional_x <= 0:
            raise RiskError("límites de exposición inválidos")
        if not 0 < self.max_stop_pct < 1 or self.min_stop_ticks < 1 or not 0 < self.max_daily_loss_pct < 1:
            raise RiskError("límites de stop/pérdida diaria inválidos")
        if self.pause_after_consecutive_losses < 1 or self.pause_duration_ms < 0:
            raise RiskError("pausa inválida")


@dataclass(frozen=True)
class SizingPlan:
    symbol: str
    direction: str
    quantity: Decimal
    entry_ref: Decimal           # precio de referencia (ask/bid o apertura siguiente) sin slippage
    entry_effective: Decimal     # con slippage estimado
    stop_price: Decimal
    take_profit: Decimal
    risk_budget: float
    est_risk: float              # pérdida estimada si salta el stop (incluye costes); <= risk_budget
    notional: float
    est_fees_round_trip: float
    est_slippage_cost: float
    margin_required: float
    r_distance: float


@dataclass(frozen=True)
class Rejection:
    reason: str
    detail: str = ""


def _finite_pos(*vals) -> bool:
    return all(v is not None and isinstance(v, (int, float, Decimal)) and math.isfinite(float(v)) and float(v) > 0 for v in vals)


def round_down(v: Decimal, step: Decimal) -> Decimal:
    return (v / step).to_integral_value(rounding=ROUND_FLOOR) * step


def round_up(v: Decimal, step: Decimal) -> Decimal:
    return (v / step).to_integral_value(rounding=ROUND_CEILING) * step


def build_plan(symbol: str, direction: str, entry_ref: float, stop: float, equity: float, inst: Optional[Instrument],
               p: RiskParams) -> "SizingPlan | Rejection":
    """Calcula SL/TP/cantidad. Devuelve Rejection si algo no puede estimarse o incumple las reglas del contrato."""
    if direction not in ("LONG", "SHORT"):
        return Rejection("BAD_DIRECTION", direction)
    if inst is None or not inst.rules_complete or not inst.is_trading:
        return Rejection("INSTRUMENT_RULES_UNAVAILABLE", symbol)
    if not _finite_pos(equity, entry_ref, stop):
        return Rejection("RISK_NOT_ESTIMABLE", f"equity={equity} entry={entry_ref} stop={stop}")
    long = direction == "LONG"
    tick, step = inst.tick_size, inst.step_size
    slip, fee = p.slippage_bps / 1e4, p.taker_fee_bps / 1e4
    ref = Decimal(str(entry_ref))
    # redondeo del stop hacia el lado que aleja del precio (nunca más cerca de lo calculado)
    stop_d = round_down(Decimal(str(stop)), tick) if long else round_up(Decimal(str(stop)), tick)
    if stop_d <= 0:
        return Rejection("BAD_STOP", "stop no positivo")
    if (long and stop_d >= ref) or (not long and stop_d <= ref):
        return Rejection("STOP_WRONG_SIDE", f"entry={ref} stop={stop_d}")
    dist = abs(ref - stop_d)
    if dist < tick * p.min_stop_ticks:
        return Rejection("STOP_TOO_TIGHT", f"{dist} < {p.min_stop_ticks} ticks")
    if float(dist / ref) > p.max_stop_pct:
        return Rejection("STOP_TOO_WIDE", f"{float(dist / ref):.4f} > {p.max_stop_pct}")
    e_eff = ref * (Decimal(1) + Decimal(str(slip)) * (1 if long else -1))
    s_eff = stop_d * (Decimal(1) - Decimal(str(slip)) * (1 if long else -1))
    unit_loss = abs(e_eff - s_eff) + Decimal(str(fee)) * (e_eff + s_eff)   # comisiones de entrada + salida en stop
    budget = equity * p.risk_per_trade
    if unit_loss <= 0:
        return Rejection("RISK_NOT_ESTIMABLE", "pérdida unitaria no positiva")
    qty = round_down(Decimal(str(budget)) / unit_loss, step)
    if qty < inst.min_qty:
        return Rejection("QTY_BELOW_MIN", f"{qty} < minQty {inst.min_qty}")      # nunca se redondea al alza: excedería el 1 %
    if inst.max_qty is not None and inst.max_qty > 0 and qty > inst.max_qty:
        qty = round_down(inst.max_qty, step)
    notional = float(qty * ref)
    if qty * ref < inst.min_notional:
        return Rejection("NOTIONAL_BELOW_MIN", f"{qty * ref} < {inst.min_notional}")
    if notional > p.max_position_notional_x * equity:
        # se reduce la cantidad al tope de nocional por posición (el riesgo real baja)
        qty = round_down(Decimal(str(p.max_position_notional_x * equity)) / ref, step)
        notional = float(qty * ref)
        if qty < inst.min_qty or qty * ref < inst.min_notional:
            return Rejection("POSITION_CAP_BELOW_MIN", symbol)
    est_risk = float(qty * unit_loss)
    if est_risk > budget * (1 + 1e-9):
        return Rejection("RISK_EXCEEDS_BUDGET", f"{est_risk} > {budget}")
    r_dist = e_eff - stop_d if long else stop_d - e_eff
    tp_raw = e_eff + Decimal(str(p.rr)) * r_dist if long else e_eff - Decimal(str(p.rr)) * r_dist
    tp = round_up(tp_raw, tick) if long else round_down(tp_raw, tick)
    return SizingPlan(symbol, direction, qty, ref, e_eff, stop_d, tp, budget, est_risk, notional,
                      float(qty * (e_eff + s_eff) * Decimal(str(fee))), float(qty * (abs(e_eff - ref) + abs(s_eff - stop_d))),
                      notional / p.leverage, float(r_dist))


@dataclass
class RiskState:
    open_symbols: Dict[str, float] = field(default_factory=dict)    # símbolo -> nocional
    day_start_ms: int = -1          # centinela: el primer chequeo siempre inicializa el día (incluso con reloj en 1970)
    day_start_equity: float = 0.0
    realized_today: float = 0.0
    consecutive_losses: int = 0
    paused_until_ms: int = 0
    manual_halt: bool = False
    log: List[str] = field(default_factory=list)


def unrealized_loss_total(pnl) -> Optional[float]:
    """Suma de las pérdidas no realizadas INDIVIDUALES (<= 0). Las ganancias abiertas no compensan pérdidas.
    Acepta un PnL por posición (secuencia, posiblemente vacía) o un único valor; None/NaN/inf/no numérico -> None (bloquea)."""
    vals = [pnl] if isinstance(pnl, (int, float, Decimal)) or pnl is None else list(pnl)
    total = 0.0
    for v in vals:
        if v is None or isinstance(v, bool):
            return None
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(f):
            return None
        total += min(f, 0.0)
    return total


class RiskManager:
    def __init__(self, params: Optional[RiskParams] = None):
        self.p = params or RiskParams()
        self.s = RiskState()

    # ---- ciclo diario / resultados ----
    def start_day_if_needed(self, now_ms: int, equity: float) -> None:
        day = now_ms - now_ms % DAY_MS
        if day != self.s.day_start_ms:
            self.s.day_start_ms, self.s.realized_today = day, 0.0
            self.s.day_start_equity = equity if _finite_pos(equity) else 0.0

    def record_close(self, symbol: str, net_pnl: float, now_ms: int) -> None:
        self.s.open_symbols.pop(symbol, None)
        self.s.realized_today += net_pnl
        if net_pnl < 0:
            self.s.consecutive_losses += 1
            if self.s.consecutive_losses >= self.p.pause_after_consecutive_losses:
                self.s.paused_until_ms = now_ms + self.p.pause_duration_ms
                self.s.log.append(f"PAUSE@{now_ms}")
        else:
            self.s.consecutive_losses = 0

    def release(self, symbol: str) -> None:
        """Libera una reserva de exposición sin registrar resultado (no altera pérdidas consecutivas)."""
        self.s.open_symbols.pop(symbol, None)

    def record_open(self, symbol: str, notional: float) -> None:
        self.s.open_symbols[symbol] = notional

    def resume(self) -> None:
        """Reanudación manual tras pausa. No hay reanudación automática de pérdidas ni aumento de tamaño."""
        self.s.consecutive_losses, self.s.paused_until_ms, self.s.manual_halt = 0, 0, False

    # ---- puerta de entrada ----
    def check_entry(self, plan: SizingPlan, equity: float, available_margin: float, now_ms: int,
                    unrealized_pnl: Union[None, float, Sequence[Optional[float]]] = 0.0, exchange_notional: float = 0.0) -> Optional[Rejection]:
        """unrealized_pnl=None significa DESCONOCIDO y bloquea (nunca se asume cero). OrderManager lo pasa siempre explícito.
        exchange_notional: exposición real leída del exchange; se usa si supera a la contabilidad interna."""
        s, p = self.s, self.p
        unrealized_loss = unrealized_loss_total(unrealized_pnl)
        if unrealized_loss is None:
            return Rejection("UNREALIZED_PNL_UNAVAILABLE", "no se puede evaluar la pérdida diaria total")
        if not _finite_pos(equity) or available_margin is None or not math.isfinite(available_margin):
            return Rejection("RISK_NOT_ESTIMABLE", "patrimonio/margen desconocido")
        self.start_day_if_needed(now_ms, equity)
        if s.manual_halt:
            return Rejection("MANUAL_HALT")
        if now_ms < s.paused_until_ms:
            return Rejection("PAUSED_CONSECUTIVE_LOSSES", f"hasta {s.paused_until_ms}")
        if s.day_start_equity > 0 and s.realized_today + unrealized_loss <= -p.max_daily_loss_pct * s.day_start_equity:
            return Rejection("DAILY_LOSS_LIMIT", f"realizada={s.realized_today:.2f} no_realizada={unrealized_loss:.2f}")
        if plan.symbol in s.open_symbols:
            return Rejection("DUPLICATE_POSITION", plan.symbol)
        if len(s.open_symbols) >= p.max_open_positions:
            return Rejection("MAX_POSITIONS", str(len(s.open_symbols)))
        total = max(sum(s.open_symbols.values()), exchange_notional) + plan.notional
        if total > p.max_total_notional_x * equity:
            return Rejection("EXPOSURE_LIMIT", f"{total:.2f}")
        if plan.margin_required > available_margin:
            return Rejection("INSUFFICIENT_MARGIN", f"{plan.margin_required:.2f} > {available_margin:.2f}")
        if plan.est_risk > plan.risk_budget * (1 + 1e-9):
            return Rejection("RISK_EXCEEDS_BUDGET")
        return None

    def snapshot(self) -> dict:
        s = self.s
        return {"open_symbols": dict(s.open_symbols), "day_start_ms": s.day_start_ms, "day_start_equity": s.day_start_equity,
                "realized_today": s.realized_today, "consecutive_losses": s.consecutive_losses,
                "paused_until_ms": s.paused_until_ms, "manual_halt": s.manual_halt}

    def restore(self, d: dict) -> None:
        self.s = RiskState(open_symbols=dict(d.get("open_symbols", {})), day_start_ms=d.get("day_start_ms", -1),
                           day_start_equity=d.get("day_start_equity", 0.0), realized_today=d.get("realized_today", 0.0),
                           consecutive_losses=d.get("consecutive_losses", 0), paused_until_ms=d.get("paused_until_ms", 0),
                           manual_halt=d.get("manual_halt", False))
