"""
Print the evaluation questions with their expected answers, and check the server can give them.

PLAN
  evals/questions.json holds, for each question, the tool call that answers it, what the answer
  must and must not say, and a database query for the figures. The figures themselves are not in
  the repo: it holds no fund data, and a fixed number would go stale with the next catalogue.
  They come from plain SQL instead of from the server's own code, so a mistake in the server can't
  also hide in the expected answer.
  Then each call is made for real. A figure missing from the server's reply is an error: no
  assistant could answer that question correctly.
  Run:  python scripts/show_expected.py > expected.md
"""

import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import Client

from fund_catalogue_mcp.catalogue import Catalogue
from fund_catalogue_mcp.demo import write_demo
from fund_catalogue_mcp.server import build_server

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "evals" / "questions.json"


# GOAL:   the figures a correct answer must contain.
# HOW:    run the question's own query on a separate read-only connection.
# RESULT: rows such as {"cost_pct": 0.28}; an empty list if the question has no figures.
def expected_figures(path: Path, sql: str | None) -> list[dict[str, Any]]:
    if not sql:
        return []
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql)]
    finally:
        con.close()


def values_in(reply: Any) -> set[Any]:
    if isinstance(reply, dict):
        return set().union(*map(values_in, reply.values()))
    if isinstance(reply, list):
        return set().union(*map(values_in, reply))
    return {reply}


async def show(paths: dict[str, Path]) -> list[str]:
    problems = []
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    for q in questions:
        path = paths[q["catalogue"]]
        figures = expected_figures(path, q["figures_sql"])
        print(f"## {q['id']}. {q['question']}\n")
        print(f"- Set: {q['split']} · type: {q['kind']} · catalogue: {q['catalogue']}")
        if q["call"]:
            args = json.dumps(q["call"]["args"], ensure_ascii=False)
            print(f"- Tool: `{q['call']['tool']}` {args}")
        for row in figures:
            print("- Figures: " + " · ".join(f"{k} = {v}" for k, v in row.items()))
        for text in q["must"]:
            print(f"- Must: {text}")
        for text in q["must_not"]:
            print(f"- Must not: {text}")
        print()
        if q["call"]:
            catalogue = Catalogue(path)
            async with Client(await build_server(lambda c=catalogue: c)) as client:
                reply = await client.call_tool(q["call"]["tool"], q["call"]["args"])
            catalogue.close()
            given = values_in(reply.structured_content)
            missing = [v for row in figures for v in row.values() if v not in given]
            if missing:
                problems.append(f"question {q['id']}: the server's reply lacks {missing}")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalogue", type=Path, default=ROOT / "data" / "catalogue.sqlite")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # Windows would write its own encoding to a file
    with tempfile.TemporaryDirectory() as tmp:
        paths = {"real": args.catalogue, "demo": write_demo(Path(tmp) / "demo.sqlite")}
        problems = asyncio.run(show(paths))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
