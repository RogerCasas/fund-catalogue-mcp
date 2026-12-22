"""
Measure how often get_document_excerpt returns the right section of a fund's document.

PLAN
  Two sets of questions, scored the same way: does the first passage, and do the first three,
  come from a section that answers the question?
    - dev:  evals/search_dev.csv, short key words, each asked about every document. Used to tune.
    - test: fund-doc-assistant's data/eval/retrieval.csv, full questions about named funds,
            written before this search existed. Only for checking: never tune on it.
  The section label is only a stand-in, because two-column PDFs mislabel some passages, and the
  search itself uses the label. So seven dev questions are also checked by words the answer must
  contain (column "text"). That caught a version with better section scores and worse passages.
  Run:  python scripts/eval_search.py [--verbose]
"""

import argparse
import csv
import re
from collections.abc import Iterator
from pathlib import Path

from fund_catalogue_mcp.catalogue import Catalogue, CatalogueError

ROOT = Path(__file__).resolve().parents[1]
KIDS = ROOT.parent / "fund-doc-assistant" / "data"
Case = tuple[str, str, set[str], str]  # isin, query, sections that answer it, words it must have


def read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def dev_cases(catalogue: Catalogue) -> Iterator[Case]:
    for row in read(ROOT / "evals" / "search_dev.csv"):
        for isin in sorted(catalogue.documented):
            yield isin, row["query"], set(row["sections"].split("|")), row["text"]


# GOAL:   turn the other project's questions into cases for this one.
# HOW:    its fund numbers become ISINs; a question about two funds becomes two cases. Questions
#         that name no fund are skipped, because this tool always needs one.
# RESULT: one case per question and fund with a document here.
def test_cases(catalogue: Catalogue) -> Iterator[Case]:
    isins = {r["fund_id"]: r["isin"] for r in read(KIDS / "manifest.csv")}
    for row in read(KIDS / "eval" / "retrieval.csv"):
        for fund_id in filter(None, row["fund_ids"].split(";")):
            if isins[fund_id] in catalogue.documented:
                yield isins[fund_id], row["question"], set(row["sections"].split("|")), ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalogue", type=Path, default=ROOT / "data" / "catalogue.sqlite")
    parser.add_argument("--verbose", action="store_true", help="list the misses")
    args = parser.parse_args()
    catalogue = Catalogue(args.catalogue)
    for name, cases in (("dev", dev_cases(catalogue)), ("test", test_cases(catalogue))):
        total = first = top3 = worded = right = 0
        for isin, query, wanted, words in cases:
            try:
                found = catalogue.excerpts(isin, query=query).excerpts
            except CatalogueError:  # nothing found
                found = []
            got = [e.section for e in found]
            total += 1
            first += bool(got) and got[0] in wanted
            top3 += bool(wanted & set(got))
            if words:
                worded += 1
                right += bool(found and re.search(words, found[0].text, re.IGNORECASE))
            if args.verbose and not wanted & set(got[:1]):
                print(f"  {name} {isin} {query!r}: wanted {'|'.join(sorted(wanted))}, got {got}")
        print(
            f"{name}: {total} cases, first {first / total:.0%}, in first three {top3 / total:.0%}"
        )
        if worded:
            print(f"  first passage has the expected words: {right} of {worded}")


if __name__ == "__main__":
    main()
