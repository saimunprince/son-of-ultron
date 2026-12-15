"""Audit 2026-12-15: boto3, docker and baidusearch were installed and imported at every start, and nothing SYRAX runs
uses them. They are no longer in requirements.txt; the upstream modules import them optionally. SYRAX must start
without them."""

import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

CODE = """
import sys, importlib
BLOCK = {"boto3", "botocore", "docker", "baidusearch"}
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCK:
            raise ImportError("not installed: " + name)
sys.meta_path.insert(0, Block())
for m in ("syrax.server", "syrax.agent", "syrax.core", "syrax.brains", "syrax.tools", "syrax.research", "app.sandbox.client"):
    importlib.import_module(m)
from app.tool.search.baidu_search import BaiduSearchEngine
try:
    BaiduSearchEngine().perform_search("x")
except RuntimeError as e:
    assert "baidusearch" in str(e)
else:
    raise SystemExit("the engine ran without its package")
print("STARTS")
"""


def test_syrax_imports_without_the_three_packages():
    out = subprocess.run([sys.executable, "-c", CODE], cwd=str(BACKEND), capture_output=True, text=True, timeout=120)
    assert "STARTS" in out.stdout, out.stderr[-1500:]


def test_they_are_not_declared():
    declared = (BACKEND / "requirements.txt").read_text(encoding="utf-8")
    lines = [ln.split("#")[0].strip().lower() for ln in declared.splitlines()]
    assert not any(ln.startswith(("boto3", "docker", "baidusearch")) for ln in lines)
