"""Velas de 3 minutos de Binance Spot desde el archivo público data.binance.vision (sin claves).

Cada mes se descarga una vez, se verifica con su suma SHA-256 y se guarda en data/ema20_3m/velas/SYM-3m-AAAA-MM.csv.gz.
Solo se usan meses completos. Desde 2025 Binance publica las marcas de tiempo en microsegundos: se pasan a milisegundos.
Solo la librería estándar de Python.
"""
from __future__ import annotations
import csv
import gzip
import hashlib
import io
import time
import urllib.request
import zipfile
from pathlib import Path

ARCHIVE = "https://data.binance.vision/data/spot/monthly/klines"
INTERVAL = "3m"
BAR_MS = 3 * 60 * 1000
UA = "CryptoRadar/1.0"


def _ctx():
    try:
        from radar.data import _context
        return _context()
    except Exception:  # noqa
        import ssl
        return ssl.create_default_context()


def _get(url, timeout=60, retries=3):
    err = None
    for a in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            err = e
        except Exception as e:  # noqa
            err = e
        time.sleep(2 * (a + 1))
    raise err


def months(start, end):
    """'2023-01', '2023-03' -> ['2023-01', '2023-02', '2023-03']"""
    y, m = map(int, start.split("-")); ye, me = map(int, end.split("-"))
    out = []
    while (y, m) <= (ye, me):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def parse_rows(text):
    """CSV de Binance -> lista de (t_ms, o, h, l, c, v). Ignora una cabecera si la hay."""
    rows = []
    for r in csv.reader(io.StringIO(text)):
        if not r or not r[0].strip().isdigit():
            continue
        t = int(r[0])
        if t > 10 ** 14:          # microsegundos (archivo 2025+)
            t //= 1000
        rows.append((t, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])))
    return rows


def download_month(sym, month, cache_dir, log=print):
    cache_dir = Path(cache_dir); cache_dir.mkdir(parents=True, exist_ok=True)
    out = cache_dir / f"{sym}-{INTERVAL}-{month}.csv.gz"
    if out.exists():
        return out
    name = f"{sym}-{INTERVAL}-{month}.zip"
    url = f"{ARCHIVE}/{sym}/{INTERVAL}/{name}"
    blob = _get(url)
    try:
        expected = _get(url + ".CHECKSUM").decode().split()[0].strip().lower()
        got = hashlib.sha256(blob).hexdigest()
        if got != expected:
            raise ValueError(f"suma SHA-256 distinta en {name}")
    except urllib.error.HTTPError:
        log(f"  aviso: {name} no tiene archivo CHECKSUM; se usa sin verificar")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = parse_rows(text)
    tmp = out.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        w = csv.writer(f)
        w.writerow(["t", "o", "h", "l", "c", "v"])
        w.writerows(rows)
    tmp.replace(out)
    return out


def download(symbols, start, end, cache_dir, log=print):
    ms = months(start, end)
    for s in symbols:
        missing = 0
        for m in ms:
            try:
                download_month(s, m, cache_dir, log)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    missing += 1
                    continue
                raise
        log(f"  {s}: {len(ms) - missing} de {len(ms)} meses" + (f" ({missing} no existen en el archivo)" if missing else ""))


def load(sym, start, end, cache_dir):
    """Velas ordenadas y sin duplicados: dict de listas t, o, h, l, c, v y el número de huecos (> 1 vela)."""
    t, o, h, l, c, v = [], [], [], [], [], []
    for m in months(start, end):
        p = Path(cache_dir) / f"{sym}-{INTERVAL}-{m}.csv.gz"
        if not p.exists():
            continue
        with gzip.open(p, "rt") as f:
            rd = csv.reader(f); next(rd, None)
            for r in rd:
                ti = int(r[0])
                if t and ti <= t[-1]:
                    continue
                t.append(ti); o.append(float(r[1])); h.append(float(r[2])); l.append(float(r[3]))
                c.append(float(r[4])); v.append(float(r[5]))
    gaps = sum(1 for i in range(1, len(t)) if t[i] - t[i - 1] > BAR_MS)
    return {"sym": sym, "t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "gaps": gaps}
