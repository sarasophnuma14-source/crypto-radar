"""Pruebas de las estrategias diarias sin EMA (radar/diario). Datos sintéticos, sin red.
python3 tests/test_diario.py -v"""
import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from radar.diario import estudio as E  # noqa: E402

DAY = E.DAY
T0 = 1_704_067_200_000          # 2024-01-01, lunes


def spot_from(closes):
    return {T0 + i * DAY: (c, c * 1.001, c * 0.999, c) for i, c in enumerate(closes)}


class T(unittest.TestCase):
    def test_variants(self):
        vs = E.variants()
        self.assertEqual(len(vs), 14); self.assertEqual(len({E.vid(p) for p in vs}), 14)

    def test_donchian_enters_on_breakout_and_exits(self):
        c = [100.0] * 30 + [110.0] * 5 + [90.0] * 5
        t = [T0 + i * DAY for i in range(len(c))]
        w = E.weights_directional({"familia": "A", "N": 20, "M": 10, "vol": False}, t, [x * 1.001 for x in c], [x * 0.999 for x in c], c)
        self.assertEqual(w[29], 0.0); self.assertEqual(w[30], 1.0); self.assertEqual(w[35], 0.0)

    def test_momentum_only_changes_on_monday(self):
        c = [100.0 + i for i in range(60)]
        t = [T0 + i * DAY for i in range(60)]
        w = E.weights_directional({"familia": "B", "L": 30, "vol": False}, t, c, c, c)
        first = w.index(1.0)
        self.assertEqual((t[first] // DAY + 3) % 7, 0)

    def test_costs_and_next_open_execution(self):
        sp = spot_from([100.0] * 25 + [120.0] * 10)
        r, tr = E.sim_pair({"familia": "A", "N": 20, "M": 10, "vol": False}, "BTCUSDT", sp, {}, [], "base")
        days = sorted(sp)
        k = 25                                           # señal al cierre del día 25, entra en la apertura del 26
        self.assertAlmostEqual(r[days[k + 1]], -0.0012)  # solo el coste de entrada: el precio ya no se mueve
        self.assertEqual(r[days[k]], 0.0)

    def test_carry_collects_funding_without_price_risk(self):
        n = 20
        sp = spot_from([100.0 + i for i in range(n)]); pp = spot_from([100.0 + i for i in range(n)])
        fund = [(T0 + i * 8 * 3_600_000 + 5, 0.0002) for i in range(3 * n)]
        r, _ = E.sim_pair({"familia": "C", "umbral": 0.0001}, "BTCUSDT", sp, pp, fund, "base")
        held = [v for v in r.values() if v > 0]
        self.assertTrue(held)
        self.assertAlmostEqual(max(held), 0.5 * 3 * 0.0002, places=9)


if __name__ == "__main__":
    unittest.main()
