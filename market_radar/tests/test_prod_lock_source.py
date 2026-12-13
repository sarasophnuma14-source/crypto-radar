"""Auditoría estática (Fase I): la capa de ejecución no puede alcanzar producción ni endpoints peligrosos."""
import re
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[1]
EXEC_SOURCES = [p for d in ("execution", "runtime", "paper", "persistence") for p in (PKG / d).glob("*.py")]


class ProductionLockSourceTests(unittest.TestCase):
    def test_no_dangerous_endpoints(self):
        for p in EXEC_SOURCES:
            t = p.read_text()
            for bad in ("/sapi/", "withdraw", "/transfer", "apply-withdraw", "listenKey", "/fapi/v1/leverage", "/fapi/v1/marginType"):
                code = re.sub(r'""".*?"""', "", t, flags=re.S)
                if p.name == "guard.py" or bad in code.split("#")[0] and False:
                    continue
                self.assertNotIn(bad.lower(), code.lower(), f"{p.name}: {bad}")

    def test_production_hosts_only_in_guard_denylist(self):
        for p in EXEC_SOURCES:
            if p.name == "guard.py":
                continue
            t = p.read_text()
            for host in ("fapi.binance.com", "api.binance.com"):
                self.assertNotIn(host, t, f"{p.name} menciona {host}")

    def test_production_credentials_never_read(self):
        for p in PKG.rglob("*.py"):
            if "tests" in p.relative_to(PKG).parts:
                continue
            t = p.read_text()
            self.assertNotRegex(t, r"""environ(\.get|\[)\(?\s*["']BINANCE_(API_KEY|API_SECRET|SECRET)["']""", p.name)

    def test_live_flag_is_never_set_by_code(self):
        for p in PKG.rglob("*.py"):
            if "tests" in p.relative_to(PKG).parts:
                continue
            self.assertNotRegex(p.read_text(), r"""BINANCE_LIVE_ENABLED["']?\s*\]?\s*=\s*["'](true|1|yes)""", p.name)

    def test_no_hardcoded_secrets(self):
        for p in PKG.rglob("*.py"):
            self.assertNotRegex(p.read_text(), r"""["'][A-Za-z0-9]{64}["']""", f"posible secreto en {p.name}")


if __name__ == "__main__":
    unittest.main()
