"""
Measure how often get_document_excerpt returns the right section of a fund's document.

PLAN
  Two sets of questions, scored the same way: does the first passage, and do the first three,
  come from a section that answers the question?
    - dev:  evals/search_dev.csv, short key words, each asked about every document. Used to tune.
    - test: fund-doc-assistant's data/eval/retrieval.csv, full questions about named funds,
            written months before this search. Only for checking: never tune on it.
  The section label is a stand-in for "the passage answers": two-column PDFs mislabel some.
  Run:  python scripts/eval_search.py [--verbose]
"""

import argparse
import csv
from collections.abc import Iterator
from pathlib import Path

from fund_catalogue_mcp.catalogue import Catalogue, CatalogueError

ROOT = Path(__file__).resolve().parents[1]
KIDS = ROOT.parent / "fund-doc-assistant" / "data"
Case = tuple[str, str, set[str]]  # (isin, query, sections that answer it)


def read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def dev_cases(catalogue: Catalogue) -> Iterator[Case]:
    for row in read(ROOT / "evals" / "search_dev.csv"):
        for isin in sorted(catalogue.documented):
            yield isin, row["query"], set(row["sections"].split("|"))


# GOAL:   turn the other project's questions into cases for this one.
# HOW:    its fund numbers become ISINs; a question about two funds becomes two cases. Questions
#         that name no fund are skipped, because this tool always needs one.
# RESULT: one case per question and fund with a document here.
def test_cases(catalogue: Catalogue) -> Iterator[Case]:
    isins = {r["fund_id"]: r["isin"] for r in read(KIDS / "manifest.csv")}
    for row in read(KIDS / "eval" / "retrieval.csv"):
        for fund_id in filter(None, row["fund_ids"].split(";")):
            if isins[fund_id] in catalogue.documented:
                yield isins[fund_id], row["question"], set(row["sections"].split("|"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalogue", type=Path, default=ROOT / "data" / "catalogue.sqlite")
    parser.add_argument("--verbose", action="store_true", help="list the misses")
    args = parser.parse_args()
    catalogue = Catalogue(args.catalogue)
    for name, cases in (("dev", dev_cases(catalogue)), ("test", test_cases(catalogue))):
        total = first = top3 = 0
        for isin, query, wanted in cases:
            try:
                got = [e.section for e in catalogue.excerpts(isin, query=query).excerpts]
            except CatalogueError:  # nothing found
                got = []
            total += 1
            first += bool(got) and got[0] in wanted
            top3 += bool(wanted & set(got))
            if args.verbose and not wanted & set(got[:1]):
                print(f"  {name} {isin} {query!r}: wanted {'|'.join(sorted(wanted))}, got {got}")
        print(f"{name}: {total} cases, first {first / total:.0%}, in first three {top3 / total:.0%}")


if __name__ == "__main__":
    main()
