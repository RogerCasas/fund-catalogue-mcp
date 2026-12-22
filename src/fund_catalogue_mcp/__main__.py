"""
Start the server:  fund-catalogue-mcp --catalogue C:\\path\\catalogue.sqlite   (or --demo)

The assistant's app launches this command and talks to it over stdin and stdout, so nothing else
may be printed to stdout: messages and logs go to stderr.
"""

import argparse
import asyncio
import logging
import sqlite3
import sys
import tempfile
from pathlib import Path

from fund_catalogue_mcp.catalogue import Catalogue
from fund_catalogue_mcp.demo import write_demo
from fund_catalogue_mcp.server import build_server


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only MCP server over a fund catalogue")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--catalogue", type=Path, help="file built by scripts/build_catalogue.py")
    source.add_argument("--demo", action="store_true", help="use a small made-up catalogue")
    parser.add_argument("--calls-per-minute", type=float, default=60)
    args = parser.parse_args()
    if args.calls_per_minute <= 0:
        parser.error("--calls-per-minute must be above 0")
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(message)s")

    with tempfile.TemporaryDirectory() as tmp:
        path = write_demo(Path(tmp) / "demo.sqlite") if args.demo else args.catalogue
        try:
            catalogue = Catalogue(path)
        except (FileNotFoundError, RuntimeError, sqlite3.DatabaseError) as e:
            print(f"Cannot open the catalogue: {e}", file=sys.stderr)
            return 1
        try:
            asyncio.run(build_server(catalogue, per_minute=args.calls_per_minute)).run("stdio")
        finally:
            catalogue.close()  # Windows can't delete the demo file while it is open
    return 0


if __name__ == "__main__":
    sys.exit(main())
