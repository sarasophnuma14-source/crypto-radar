"""Velas sintéticas de 3 m para probar la máquina de estados. NO son datos de mercado."""
from market_radar.domain.models import Candle

S = 180_000


def mk(i, o, h, l, c, closed=True, sym="BTCUSDT"):
    return Candle(sym, "3m", i * S, i * S + S - 1, o, h, l, c, 10, 1000, 5, 5, 500, closed)


def from_closes(closes, sym="BTCUSDT", start=0, wick=0.05):
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        o = prev
        out.append(mk(start + k, o, max(o, c) + wick, min(o, c) - wick, c, True, sym))
        prev = c
    return out


# Tendencia alcista con pullback que cierra bajo la EMA20 y recupera (ruptura LONG en el índice 65)
UP = [100 + 0.3 * i for i in range(60)]            # 100 … 117.7
DIP = [115.5, 114.0, 112.5, 111.5, 111.0]           # cierres bajo EMA20 (índices 60-64)
BREAK_UP = [116.5]                                  # índice 65: primer cierre sobre EMA20


def long_setup():
    return from_closes(UP + DIP + BREAK_UP)


def short_setup():
    mirror = [200 - x for x in UP + DIP + BREAK_UP]
    return from_closes(mirror)


def long_signal_candles(params=None):
    """Serie completa que termina en la vela que CONFIRMA un retesteo LONG (con pendiente positiva)."""
    from market_radar.strategies.ema20_retest import Ema20Params, Ema20RetestStrategy
    params = params or Ema20Params(min_slope_per_bar=0.0)
    st = Ema20RetestStrategy(params)
    cs = long_setup()
    for c in cs:
        st.on_candle(c)
    for k in range(7):
        last = cs[-1].close
        c = mk(len(cs), last, last + 1.05, last - 0.05, last + 1.0)
        cs.append(c); st.on_candle(c)
    e = st.engine("BTCUSDT").ema
    cs.append(mk(len(cs), e + 0.4, e + 1.0, e - 0.2, e + 0.8))
    return cs
