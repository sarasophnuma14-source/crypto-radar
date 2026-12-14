"""Señales v3: corre Dev/Val o el holdout según research/senales_v3/PREREGISTRO.md.

Uso:
  python3 research/senales_v3/run.py RAW_DIR devval
  python3 research/senales_v3/run.py RAW_DIR holdout   # una sola vez (holdout.lock)
"""
import io, json, os, sys, zipfile, glob
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SEG = {"dev": ("2020-01-01", "2022-12-31"), "val": ("2023-01-01", "2024-06-30"),
       "holdout": ("2024-07-01", "2026-11-30")}
UNIV = "BTC ETH XRP BCH LTC EOS BNB XTZ LINK XLM ADA TRX XMR ETC NEO ATOM DASH ZEC ONT BAT VET DOGE QTUM IOTA ICX ZRX OMG ALGO WAVES MKR".split()
COST = {"BTC": 0.0012, "ETH": 0.0012}
ALT_COST = 0.0025


def ts(x):
    x = int(x)
    return pd.to_datetime(x, unit="us" if x > 10**14 else "ms").normalize()


def load_klines(raw, sym):
    rows = []
    for f in sorted(glob.glob(os.path.join(raw, f"k_{sym}_*.zip"))):
        with zipfile.ZipFile(f) as z:
            for n in z.namelist():
                for line in z.read(n).decode().splitlines():
                    p = line.split(",")
                    if not p[0].isdigit():
                        continue
                    rows.append((ts(p[0]), float(p[1]), float(p[4]), float(p[7])))
    df = pd.DataFrame(rows, columns=["d", "open", "close", "qvol"]).drop_duplicates("d").set_index("d").sort_index()
    return df


def load_funding(raw, sym):
    rows = []
    for f in sorted(glob.glob(os.path.join(raw, f"f_{sym}_*.zip"))):
        with zipfile.ZipFile(f) as z:
            for n in z.namelist():
                for line in z.read(n).decode().splitlines():
                    p = line.split(",")
                    if not p[0].isdigit():
                        continue
                    rows.append((ts(p[0]), float(p[2])))
    s = pd.DataFrame(rows, columns=["d", "r"]).groupby("d")["r"].mean()
    return s.sort_index()


def build(raw):
    k = {s: load_klines(raw, s) for s in UNIV}
    days = pd.date_range("2019-01-01", "2026-11-30", freq="D")
    O = pd.DataFrame(index=days); C = pd.DataFrame(index=days); V = pd.DataFrame(index=days)
    gaps = {}
    for s, df in k.items():
        df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="D"))
        gaps[s] = int(df["open"].isna().sum())
        df = df.ffill()  # huecos internos: se repite el último precio (retorno 0)
        O[s] = df["open"]; C[s] = df["close"]; V[s] = df["qvol"]
    # salida forzada de monedas que dejan de cotizar: último cierre con recorte del 10 %
    last = {s: k[s].index[-1] for s in UNIV}
    Oexit = O.copy()
    for s in UNIV:
        if last[s] < days[-1]:
            Oexit.loc[Oexit.index > last[s], s] = C.loc[last[s], s] * 0.9
    fund = {s: load_funding(raw, s).reindex(days) for s in ("BTC", "ETH")}
    return O, C, V, Oexit, fund, last, gaps


def oo(O):
    """retorno de apertura d a apertura d+1, asignado a d"""
    return O.shift(-1) / O - 1


def sleeve(active, r, cost):
    """active[d]: 1 si se tiene el activo durante el día d (abrir d a abrir d+1)."""
    a = active.fillna(0).astype(float)
    turn = a.diff().abs().fillna(a.iloc[0])
    return a * r - turn * cost, int(((a == 1) & (a.shift(1).fillna(0) == 0)).sum())


def hold_after(sig, H):
    """sig[t] True -> activo de t+1 a t+H; señales nuevas extienden."""
    idx = sig.index; out = np.zeros(len(idx)); end = -1
    sv = sig.fillna(False).values
    for i in range(len(idx)):
        if end >= i:
            out[i] = 1
        if sv[i]:
            end = i + H
    return pd.Series(out, index=idx)


def two_sleeves(actives, R, mult):
    tot = 0; trades = {}
    for s in ("BTC", "ETH"):
        r, _ = sleeve(actives[s], R[s].fillna(0), COST[s] * mult)
        tot = tot + 0.5 * r
    return tot, actives


def count_entries(a, seg):
    a = a.loc[seg[0]:seg[1]].fillna(0)
    prev = a.shift(1).fillna(0)
    return int(((a == 1) & (prev == 0)).sum())


def strat_H1(O, C, R, N):
    act = {s: (C[s] > C[s].rolling(N).mean()).astype(float).shift(1) for s in ("BTC", "ETH")}
    return act


def strat_H2(O, C, R, H):
    act = {}
    for s in ("BTC", "ETH"):
        r = C[s].pct_change()
        sd = r.rolling(30).std().shift(1)
        sig = r < -2 * sd
        act[s] = hold_after(sig, H)
    return act


def strat_H3(fund, H):
    act = {}
    for s in ("BTC", "ETH"):
        f3 = fund[s].rolling(3).mean()
        p10 = f3.shift(1).rolling(365, min_periods=180).quantile(0.10)
        sig = (f3 < p10) & p10.notna()
        act[s] = hold_after(sig, H)
    return act


def strat_H4(O, C, V, Oexit, last, k, filt, mult):
    """Devuelve retorno diario (asignado a cada día d de abrir d a abrir d+1) y entradas por fecha."""
    days = O.index
    R = Oexit.shift(-1) / Oexit - 1
    vol30 = V.rolling(30).sum()
    ret7 = C / C.shift(7) - 1
    nobs = C.notna().cumsum()
    btc_ok = C["BTC"] > C["BTC"].rolling(100).mean()
    w = pd.Series(0.0, index=UNIV); rets = pd.Series(0.0, index=days); entries = pd.Series(0, index=days)
    held = set()
    for i, d in enumerate(days[:-1]):
        if d.weekday() == 0 and i > 0:  # lunes: decide con el cierre del domingo
            prev = days[i - 1]
            elig = [s for s in UNIV if nobs.loc[prev, s] >= 30 and last[s] >= d and pd.notna(vol30.loc[prev, s]) and pd.notna(ret7.loc[prev, s])]
            top = sorted(elig, key=lambda s: -vol30.loc[prev, s])[:15]
            pick = sorted(top, key=lambda s: ret7.loc[prev, s])[:k]
            if filt and not bool(btc_ok.loc[prev]):
                pick = []
            neww = pd.Series(0.0, index=UNIV)
            for s in pick:
                neww[s] = 1.0 / k
            c = sum(abs(neww[s] - w[s]) * (COST.get(s, ALT_COST) * mult) for s in UNIV)
            entries[d] = len(set(pick) - held)
            held = set(pick); w = neww
        else:
            c = 0.0
        r = R.loc[d].fillna(0)
        gross = float((w * r).sum())
        rets[d] = gross - c
        # deriva de pesos dentro de la semana
        tot = float(w.sum())
        if tot > 0:
            nv = w * (1 + r)
            w = nv / (1 + gross) if (1 + gross) != 0 else nv
    return rets, entries


def bench_H4(O, C, V, Oexit, last):
    days = O.index; R = Oexit.shift(-1) / Oexit - 1
    vol30 = V.rolling(30).sum(); nobs = C.notna().cumsum()
    w = pd.Series(0.0, index=UNIV); out = pd.Series(0.0, index=days)
    for i, d in enumerate(days[:-1]):
        if d.weekday() == 0 and i > 0:
            prev = days[i - 1]
            elig = [s for s in UNIV if nobs.loc[prev, s] >= 30 and last[s] >= d and pd.notna(vol30.loc[prev, s])]
            top = sorted(elig, key=lambda s: -vol30.loc[prev, s])[:15]
            w = pd.Series(0.0, index=UNIV)
            for s in top:
                w[s] = 1.0 / len(top)
        r = R.loc[d].fillna(0); g = float((w * r).sum()); out[d] = g
        if w.sum() > 0:
            w = w * (1 + r) / (1 + g)
    return out


def stats(r, seg):
    x = r.loc[seg[0]:seg[1]].dropna()
    sd = x.std()
    sh = float(x.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0
    eq = (1 + x).cumprod()
    return {"sharpe": round(sh, 3), "ret": round(float(eq.iloc[-1] - 1), 4),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 4)}


def all_configs(O, C, V, Oexit, fund, last, mult):
    R = oo(O)
    res = {}
    for N in (50, 100, 200):
        act = strat_H1(O, C, R, N)
        res[f"H1_N{N}"] = ("H1", two_sleeves(act, R, mult)[0], act, None)
    for H in (1, 3, 5):
        act = strat_H2(O, C, R, H)
        res[f"H2_H{H}"] = ("H2", two_sleeves(act, R, mult)[0], act, None)
    for H in (3, 7, 14):
        act = strat_H3(fund, H)
        res[f"H3_H{H}"] = ("H3", two_sleeves(act, R, mult)[0], act, None)
    for k in (3, 5):
        for filt in (False, True):
            r, ent = strat_H4(O, C, V, Oexit, last, k, filt, mult)
            res[f"H4_k{k}{'_filtro' if filt else ''}"] = ("H4", r, None, ent)
    return res


def trades(item, seg):
    fam, r, act, ent = item
    if ent is not None:
        return int(ent.loc[seg[0]:seg[1]].sum())
    return sum(count_entries(act[s], seg) for s in ("BTC", "ETH"))


def benches(O, C, V, Oexit, last):
    R = oo(O)
    bh = 0.5 * R["BTC"].fillna(0) + 0.5 * R["ETH"].fillna(0)
    return {"BH_50_50": bh, "BH_BTC": R["BTC"].fillna(0), "EW_top15": bench_H4(O, C, V, Oexit, last)}


def boot_p(r, seed=20261214, B=5000, L=20):
    x = r.values - r.values.mean(); n = len(x)
    obs = r.mean() / r.std() * np.sqrt(365)
    rng = np.random.default_rng(seed); p = 1.0 / L; null = np.empty(B)
    for b in range(B):
        idx = np.empty(n, dtype=int); i = rng.integers(n)
        for t in range(n):
            if t > 0 and rng.random() >= p:
                i = (i + 1) % n
            elif t > 0:
                i = rng.integers(n)
            idx[t] = i
        y = x[idx]; null[b] = y.mean() / y.std() * np.sqrt(365)
    return float((null >= obs).mean())


def main():
    raw, mode = sys.argv[1], sys.argv[2]
    O, C, V, Oexit, fund, last, gaps = build(raw)
    res = all_configs(O, C, V, Oexit, fund, last, 1)
    bn = benches(O, C, V, Oexit, last)
    if mode == "devval":
        out = {"gaps": gaps, "configs": {}, "bench": {}}
        for name, item in res.items():
            out["configs"][name] = {sg: dict(stats(item[1], SEG[sg]), trades=trades(item, SEG[sg])) for sg in ("dev", "val")}
        for b, r in bn.items():
            out["bench"][b] = {sg: stats(r, SEG[sg]) for sg in ("dev", "val")}
        sel = {}
        for fam in ("H1", "H2", "H3", "H4"):
            names = [n for n, it in res.items() if it[0] == fam]
            best = max(names, key=lambda n: out["configs"][n]["dev"]["sharpe"])
            v = out["configs"][best]["val"]
            sel[fam] = {"config": best, "pasa_val": bool(v["sharpe"] > 0.5 and v["ret"] > 0)}
        out["seleccion"] = sel
        json.dump(out, open(os.path.join(HERE, "devval.json"), "w"), indent=1)
        print(json.dumps(out, indent=1))
    elif mode == "holdout":
        lock = os.path.join(HERE, "holdout.lock")
        if os.path.exists(lock):
            sys.exit("El holdout ya se corrió: " + open(lock).read())
        sel = json.load(open(os.path.join(HERE, "devval.json")))["seleccion"]
        go = {f: s["config"] for f, s in sel.items() if s["pasa_val"]}
        open(lock, "w").write(pd.Timestamp.utcnow().isoformat() + " " + json.dumps(go))
        res2 = all_configs(O, C, V, Oexit, fund, last, 2)
        seg = SEG["holdout"]; out = {"familias": {}}
        ps = {}
        for fam, name in go.items():
            r = res[name][1].loc[seg[0]:seg[1]]
            st = stats(res[name][1], seg)
            st["ret_costos_x2"] = stats(res2[name][1], seg)["ret"]
            st["trades"] = trades(res[name], seg)
            st["p_bootstrap"] = boot_p(r)
            ps[fam] = st["p_bootstrap"]
            out["familias"][fam] = dict(config=name, **st)
        # Holm
        order = sorted(ps, key=ps.get); m = len(order); prev = 0
        for i, f in enumerate(order):
            adj = min(1.0, max(prev, (m - i) * ps[f])); prev = adj
            out["familias"][f]["p_holm"] = round(adj, 4)
        out["bench"] = {b: stats(r, seg) for b, r in bn.items()}
        for fam, st in out["familias"].items():
            if fam == "H4":
                bsh = max(out["bench"]["BH_BTC"]["sharpe"], out["bench"]["EW_top15"]["sharpe"])
            else:
                bsh = out["bench"]["BH_50_50"]["sharpe"]
            mt = 10 if fam == "H1" else 30
            checks = {"ret>0": st["ret"] > 0, "sharpe>=0.75": st["sharpe"] >= 0.75,
                      "sharpe>referencia": st["sharpe"] > bsh, "x2>0": st["ret_costos_x2"] > 0,
                      "p_holm<0.05": st["p_holm"] < 0.05, f"trades>={mt}": st["trades"] >= mt}
            st["criterios"] = checks; st["aprobada"] = all(checks.values())
        json.dump(out, open(os.path.join(HERE, "holdout.json"), "w"), indent=1)
        print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
