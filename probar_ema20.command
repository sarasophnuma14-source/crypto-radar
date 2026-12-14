#!/bin/bash
# Prueba la estrategia EMA 20 en velas de 3 minutos con datos reales de Binance (solo investigación, no opera).
# La primera vez descarga unas 230 velas mensuales del archivo público de Binance; después usa las guardadas.
cd "$(dirname "$0")"
PY=$(command -v python3)
CRYPTO_RADAR_HOME="$(pwd)" "$PY" main.py ema20
open "data/ema20_3m/informe.md" 2>/dev/null
read -p "Pulsa Enter para cerrar…"
