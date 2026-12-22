"""
Build data/catalogue.sqlite from the local data of portfolio-builder and fund-doc-assistant.

USAGE (CMD), with the three repos side by side:
  python scripts\\build_catalogue.py
  python scripts\\build_catalogue.py --store C:\\x\\funds.sqlite --documents C:\\y\\data
"""

import argparse
from pathlib import Path

from fund_catalogue_mcp.build import build

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    near = ROOT.parent
    p.add_argument("--store", type=Path, default=near / "portfolio-builder/data/store/funds.sqlite")
    p.add_argument("--documents", type=Path, default=near / "fund-doc-assistant/data")
    p.add_argument("--out", type=Path, default=ROOT / "data" / "catalogue.sqlite")
    a = p.parse_args()
    for needed in (a.store, a.documents / "chunks.jsonl", a.documents / "manifest.csv"):
        if not needed.is_file():
            raise SystemExit(f"Not found: {needed}")
    for label, n in build(a.store, a.documents, a.out).items():
        print(f"{n:6}  {label}")
    print(f"-> {a.out}")
