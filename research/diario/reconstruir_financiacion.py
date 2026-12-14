"""Descarga el índice de prima de 1 minuto (archivo público), reconstruye la financiación y la valida."""
import sys, io, csv, gzip, zipfile, hashlib, json, urllib.request
from pathlib import Path
sys.path.insert(0, "/home/claude/crypto-radar")
from radar.diario import datos as X
from radar.ema20 import data as D
SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
R = "https://data.binance.vision/data/futures/um"
CACHE = Path("/home/claude/crypto-radar/data/diario/prima")
FCACHE = "/home/claude/crypto-radar/data/diario/velas"
MIN = 60_000; H = 3_600_000

def get(url, out):
    if out.exists():
        return
    blob = D._get(url)
    exp = D._get(url + ".CHECKSUM").decode().split()[0].strip().lower()
    assert hashlib.sha256(blob).hexdigest() == exp, url
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        txt = z.read(z.namelist()[0]).decode()
    rows = [(int(r[0]) // (1000 if int(r[0]) > 10**14 else 1), float(r[4])) for r in csv.reader(io.StringIO(txt)) if r and r[0].strip().isdigit()]
    with gzip.open(out, "wt") as f:
        csv.writer(f).writerows(rows)

def prima(sym, months, days):
    for m in months:
        get(f"{R}/monthly/premiumIndexKlines/{sym}/1m/{sym}-1m-{m}.zip", CACHE / f"{sym}-{m}.csv.gz")
    for d in days:
        get(f"{R}/daily/premiumIndexKlines/{sym}/1m/{sym}-1m-{d}.zip", CACHE / f"{sym}-{d}.csv.gz")
    p = {}
    for f in sorted(CACHE.glob(f"{sym}-*.csv.gz")):
        for t, c in csv.reader(gzip.open(f, "rt")):
            p[int(t)] = float(c)
    return p

def rebuild(p, T, hours):
    n = hours * 60
    ws = ss = 0.0
    for i in range(n):
        t = T - (n - i) * MIN
        if t in p:
            ws += i + 1; ss += (i + 1) * p[t]
    if ws == 0:
        return None
    P = ss / ws
    I = 0.0001 * hours / 8
    return P + min(max(I - P, -0.0005), 0.0005)

if __name__ == "__main__":
    mode = sys.argv[1]
    days = [f"2026-12-{d:02d}" for d in range(1, 13)]
    if mode == "validar":
        errs, xs, ys = [], [], []
        for s in SYMS:
            p = prima(s, ["2026-08", "2026-09", "2026-10", "2026-11"], [])
            fund = X.load("funding", s, "2026-09", "2026-11", FCACHE)
            for i in range(1, len(fund)):
                T, real = fund[i]
                hours = round((T - fund[i - 1][0]) / H)
                Tr = (T // MIN) * MIN
                est = rebuild(p, Tr, hours)
                if est is None:
                    continue
                errs.append(abs(est - real)); xs.append(est); ys.append(real)
            print(s, "cobros", len(fund), "intervalos", sorted({round((fund[i][0]-fund[i-1][0])/H) for i in range(1,len(fund))}))
        n = len(xs); mx = sum(xs)/n; my = sum(ys)/n
        cov = sum((a-mx)*(b-my) for a, b in zip(xs, ys)); vx = sum((a-mx)**2 for a in xs); vy = sum((b-my)**2 for b in ys)
        out = {"n": n, "error_abs_medio_pct": sum(errs)/n*100, "correlacion": cov/(vx*vy)**0.5}
        out["acepta"] = out["error_abs_medio_pct"] <= 0.001 and out["correlacion"] >= 0.9
        print(json.dumps(out))
        json.dump(out, open("/home/claude/crypto-radar/data/diario/validacion_prima.json", "w"), indent=1)
