"""Escaneo de secretos sin dependencias externas. Uso: python .github/scripts/secret_scan.py [--diff BASE] [rutas...]
Sale con 1 si encuentra algo que parezca una credencial. Nunca imprime el valor encontrado (solo archivo, línea y tipo)."""
import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "clave privada PEM": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "token de GitHub": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "asignación de secreto/clave API": re.compile(
        r"(?i)\b(api[_-]?key|api[_-]?secret|secret[_-]?key|private[_-]?key|token|password)\b[\"']?\s*[:=]\s*[\"'][A-Za-z0-9+/_\-]{24,}[\"']"),
    "cadena hex/alfanumérica de 64 caracteres (formato de clave Binance)": re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{64}(?![A-Za-z0-9])"),
}
ALLOW_64 = re.compile(r"^[0-9a-f]{64}$")   # hashes SHA-256 (manifiestos de datos, ids de commit extendidos)
SKIP_DIRS = {".git", "__pycache__", "node_modules"}
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".db", ".sqlite3", ".pyc", ".zip", ".ico", ".woff", ".woff2"}


def scan_text(name, text, out):
    for n, line in enumerate(text.splitlines(), 1):
        for kind, rx in PATTERNS.items():
            for m in rx.finditer(line):
                if kind.startswith("cadena") and ALLOW_64.match(m.group(0)):
                    continue
                out.append(f"{name}:{n}: {kind}")


def main(argv):
    found = []
    if argv[:1] == ["--diff"]:
        base = argv[1]
        diff = subprocess.run(["git", "diff", "--unified=0", f"{base}..HEAD"], capture_output=True, text=True, check=True).stdout
        cur = "?"
        for line in diff.splitlines():
            if line.startswith("+++ b/"):
                cur = line[6:]
            elif line.startswith("+") and not line.startswith("+++"):
                scan_text(cur, line[1:], found)
        scope = f"diff {base}..HEAD"
    else:
        roots = [Path(p) for p in argv] or [Path(".")]
        for root in roots:
            for f in ([root] if root.is_file() else root.rglob("*")):
                if f.is_file() and not (set(f.parts) & SKIP_DIRS) and f.suffix.lower() not in BINARY:
                    try:
                        scan_text(str(f), f.read_text(errors="ignore"), found)
                    except OSError:
                        pass
        scope = "árbol de trabajo"
    for f in found:
        print("POSIBLE SECRETO:", f)
    print(f"escaneo de secretos ({scope}): {len(found)} hallazgo(s)")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
