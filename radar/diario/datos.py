"""Velas diarias de spot y de perpetuos, y tasas de financiación, del archivo público data.binance.vision (sin claves).

Cada mes se descarga una vez, se verifica con su suma SHA-256 y se guarda en CSV comprimido. Solo la librería estándar.
"""
from __future__ import annotations
import csv
import gzip
import hashlib
import io
import urllib.error
import zipfile
from pathlib import Path

from radar.ema20 import data as D

ROOT = "https://data.binance.vision/data"
KINDS = {
    "spot": lambda s, m: f"{ROOT}/spot/monthly/klines/{s}/1d/{s}-1d-{m}.zip",
    "perp": lambda s, m: f"{ROOT}/futures/um/monthly/klines/{s}/1d/{s}-1d-{m}.zip",
    "funding": lambda s, m: f"{ROOT}/futures/um/monthly/fundingRate/{s}/{s}-fundingRate-{m}.zip",
}


def _rows(kind, text):
    out = []
    for r in csv.reader(io.StringIO(text)):
        if not r or not r[0].strip().isdigit():
            continue
        t = int(r[0])
        if t > 10 ** 14:
            t //= 1000
        if kind == "funding":
            out.append((t, float(r[2])))
        else:
            out.append((t, float(r[1]), float(r[2]), float(r[3]), float(r[4])))
    return out


def download_month(kind, sym, month, cache):
    cache = Path(cache) / kind; cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{sym}-{month}.csv.gz"
    if out.exists():
        return out
    url = KINDS[kind](sym, month)
    blob = D._get(url)
    try:
        exp = D._get(url + ".CHECKSUM").decode().split()[0].strip().lower()
        if hashlib.sha256(blob).hexdigest() != exp:
            raise ValueError(f"suma SHA-256 distinta en {url}")
    except urllib.error.HTTPError:
        pass
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        rows = _rows(kind, z.read(z.namelist()[0]).decode())
    tmp = out.with_suffix(".tmp")
    with gzip.open(tmp, "wt") as f:
        csv.writer(f).writerows(rows)
    tmp.replace(out)
    return out


def download(kinds, symbols, start, end, cache, log=print):
    for kind in kinds:
        for s in symbols:
            miss = 0
            for m in D.months(start, end):
                try:
                    download_month(kind, s, m, cache)
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                    miss += 1
            log(f"  {kind} {s} {start}..{end}: faltan {miss} meses" if miss else f"  {kind} {s} {start}..{end}: completo")


def load(kind, sym, start, end, cache):
    """spot/perp: dict t -> (o, h, l, c) por día; funding: lista ordenada de (t, tasa)."""
    rows = []
    for m in D.months(start, end):
        p = Path(cache) / kind / f"{sym}-{m}.csv.gz"
        if p.exists():
            with gzip.open(p, "rt") as f:
                rows += [tuple(float(x) if i else int(x) for i, x in enumerate(r)) for r in csv.reader(f)]
    if kind == "funding":
        return sorted(set(rows))
    return {r[0]: r[1:] for r in rows}
