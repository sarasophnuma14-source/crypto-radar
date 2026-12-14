"""Pruebas de la estrategia EMA 20 en 3 minutos (radar/ema20). Datos sintéticos, sin red.
python3 tests/test_ema20.py -v"""
import csv, gzip, json, random, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from radar.ema20 import data as D, strategy as S, study  # noqa: E402

T0 = study.month_ms("2023-01")


def walk(n, drift=0.0, vol=0.002, seed=1, p0=100.0):
    rnd = random.Random(seed)
    t, o, h, l, c, v = [], [], [], [], [], []
    px = p0
    for i in range(n):
        op = px
        px = op * (1 + drift + rnd.gauss(0, vol))
        hi = max(op, px) * (1 + abs(rnd.gauss(0, vol / 3)))
        lo = min(op, px) * (1 - abs(rnd.gauss(0, vol / 3)))
        t.append(T0 + i * D.BAR_MS); o.append(op); h.append(hi); l.append(lo); c.append(px); v.append(1.0)
    return {"sym": "X", "t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "gaps": 0}


def bars_from(closes, spread=0.001):
    o = [closes[0]] + closes[:-1]
    return {"sym": "X", "t": [T0 + i * D.BAR_MS for i in range(len(closes))], "o": o,
            "h": [max(a, b) * (1 + spread) for a, b in zip(o, closes)],
            "l": [min(a, b) * (1 - spread) for a, b in zip(o, closes)], "c": closes, "v": [1.0] * len(closes), "gaps": 0}


class T(unittest.TestCase):
    def test_parse_rows_microseconds_and_header(self):
        txt = "open_time,open,high,low,close,volume\n1735689600000000,1,2,0.5,1.5,10\n1672531200000,1,2,0.5,1.5,10\n"
        rows = D.parse_rows(txt)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], 1735689600000)
        self.assertEqual(rows[1][0], 1672531200000)

    def test_months(self):
        self.assertEqual(D.months("2023-11", "2024-02"), ["2023-11", "2023-12", "2024-01", "2024-02"])

    def test_configs_count_and_base(self):
        cs = S.configs()
        self.assertEqual(len(cs), 48)
        self.assertIn(S.BASE, cs)

    def test_entry_fills_at_next_open(self):
        b = walk(5000, seed=3)
        F = S.features(b)
        r = S.simulate(b, F, S.BASE, 0.0)
        self.assertTrue(r["trades"])
        for tr in r["trades"][:50]:
            k = tr["k_in"]
            self.assertTrue(F["ent_cruce"][k - 1], "la entrada debe venir de la señal de la vela anterior")

    def test_no_lookahead(self):
        b = walk(8000, seed=5)
        cut = 6000
        short = {k: (v[:cut] if isinstance(v, list) else v) for k, v in b.items()}
        for p in S.configs()[::7]:
            full = S.simulate(b, S.features(b), p, 0.0012)["trades"]
            part = S.simulate(short, S.features(short), p, 0.0012)["trades"]
            done = [x for x in part if x["why"] != "fin"]
            self.assertEqual([(x["k_in"], round(x["net"], 12)) for x in done],
                             [(x["k_in"], round(x["net"], 12)) for x in full[:len(done)]], S.cfg_id(p))

    def test_flat_trade_costs(self):
        closes = [100.0] * 1300 + [99.0, 101.0] + [101.0] * 3 + [99.0] * 5
        b = bars_from(closes, spread=0.0)
        r = S.simulate(b, S.features(b), S.BASE, 0.001, start=1250)
        tr = r["trades"][0]
        self.assertAlmostEqual(tr["gross"], 99.0 / 101.0 - 1, places=9)
        self.assertAlmostEqual(tr["net"], 99.0 * 0.999 / (101.0 * 1.001) - 1, places=9)

    def test_stop_wins_when_both_hit(self):
        closes = [100.0] * 1300
        b = bars_from(closes, spread=0.0)
        F = S.features(b)
        F["ent_cruce"][1300 - 3] = True           # señal forzada
        b["h"][1300 - 2] = 200.0; b["l"][1300 - 2] = 1.0     # la vela de entrada toca stop y objetivo
        F["atr"][1300 - 3] = 1.0
        p = dict(S.BASE, salida="atr_1_2")
        r = S.simulate(b, F, p, 0.0, start=1250)
        self.assertEqual(r["trades"][0]["why"], "stop")
        self.assertAlmostEqual(r["trades"][0]["gross"], -0.01, places=9)

    def test_random_walk_has_no_edge_after_costs(self):
        b = walk(60000, seed=11)
        F = S.features(b)
        r = S.simulate(b, F, S.BASE, S.cost_per_side("BTCUSDT"))
        s = S.summarize(r["trades"])
        self.assertGreater(s["operaciones"], 500)
        self.assertLess(s["retorno_neto_pct"], 0)

    def test_study_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            cache, out = Path(td) / "velas", Path(td) / "out"
            cache.mkdir()
            for j, sym in enumerate(["AAAUSDT", "BBBUSDT"]):
                b = walk(14400 * 6, vol=0.003, seed=20 + j)
                for mi, m in enumerate(D.months("2023-01", "2023-06")):
                    a, z = study.month_ms(m), study.month_ms(study.add_months(m, 1))
                    with gzip.open(cache / f"{sym}-3m-{m}.csv.gz", "wt") as f:
                        w = csv.writer(f); w.writerow(["t", "o", "h", "l", "c", "v"])
                        for i, t in enumerate(b["t"]):
                            if a <= t < z:
                                w.writerow([t, b["o"][i], b["h"][i], b["l"][i], b["c"][i], 1])
            r = study.run(cache, out, symbols=["AAAUSDT", "BBBUSDT"], download=False, log=lambda *a: None,
                          dev=("2023-01", "2023-04"), holdout=("2023-05", "2023-06"), train_m=2, test_m=1,
                          min_trades=10)
            self.assertIn(r["veredicto"], ("RENTABLE", "NO RENTABLE"))
            self.assertTrue((out / "seleccion_congelada.json").exists())
            self.assertTrue((out / "informe.md").read_text().startswith("# Estrategia EMA 20"))
            self.assertEqual(len(r["walk_forward"]["ventanas"]), 2)
            json.dumps(r)

    def test_v2_configs(self):
        cs = S.configs("v2")
        self.assertEqual(len(cs), 48)
        self.assertEqual(len({S.cfg_id(p) for p in cs}), 48)
        self.assertTrue(all(p["calentamiento"] == S.V2_WARMUP for p in cs))

    def test_v2_session_and_time_exit(self):
        b = walk(12000, seed=7, vol=0.004)
        F = S.features(b)
        p = {"entrada": "cruce", "tendencia": "1h", "salida": "tiempo_80", "atr_min": 0.005, "sesion": "eeuu",
             "calentamiento": S.V2_WARMUP}
        r = S.simulate(b, F, p, 0.0)
        self.assertTrue(r["trades"])
        for tr in r["trades"]:
            k = tr["k_in"]
            self.assertGreaterEqual(k, S.V2_WARMUP)
            hr = (b["t"][k - 1] // 3_600_000) % 24
            self.assertTrue(13 <= hr < 21, "la señal debe caer en la sesión de EE. UU.")
            self.assertLessEqual(tr["bars"], 81)
            self.assertGreaterEqual(F["atr"][k - 1] / b["c"][k - 1], 0.005)


if __name__ == "__main__":
    unittest.main()
