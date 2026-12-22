"""
The catalogue file: one small SQLite database, written once by a build step, then only read.

PLAN
  The server does not read portfolio-builder's store or fund-doc-assistant's files directly.
  A build script copies what the tools need into this file. That keeps the server independent of
  how the other two projects change, and small (a few MB instead of 215 MB of daily prices).
  Two full-text tables (FTS5, built into SQLite) serve name search and document search.
"""

import re
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

FUND_COLUMNS = [
    "isin",
    "name",
    "share_class",
    "manager",
    "manager_group",
    "asset_class",
    "asset_class_source",
    "official_category",
    "currency",
    "size_eur",
    "cost_pct",
    "cost_source",
    "entry_fee",
    "exit_fee",
    "performance_fee",
    "risk_class",
    "risk_source",
    "recommended_holding_years",
    "return_1y_pct",
    "return_3y_pct_per_year",
    "return_5y_pct_per_year",
    "volatility_pct",
    "worst_fall_pct",
    "prices_from",
    "prices_to",
    "doc_language",
    "doc_date",
    "doc_url",
]

_TABLES = f"""
CREATE TABLE funds ({", ".join(FUND_COLUMNS)}, PRIMARY KEY (isin));
CREATE TABLE passages (id INTEGER PRIMARY KEY, isin TEXT, page INTEGER, section TEXT, text TEXT);
CREATE INDEX passages_isin ON passages (isin);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
-- remove_diacritics 2: "nordica" also finds "Nórdica"
CREATE VIRTUAL TABLE funds_fts USING fts5(
    isin UNINDEXED, words, tokenize = "unicode61 remove_diacritics 2");
CREATE VIRTUAL TABLE passages_fts USING fts5(
    text, content='passages', content_rowid='id', tokenize = "unicode61 remove_diacritics 2");
"""

# Control characters (except newline and tab) and invisible or direction-changing Unicode: they
# have no place in a fund name or document, and can hide text from the person reading it.
_UNSAFE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff"
    "\U000e0000-\U000e007f]"
)


def clean(value: Any) -> Any:
    return _UNSAFE.sub("", value).strip() if isinstance(value, str) else value


# GOAL:   write a complete catalogue file, or leave the old one untouched.
# HOW:    build next to the target under a temporary name, then swap it in with one rename.
#         A crash halfway never leaves a half-filled catalogue behind.
# RESULT: a new file at `path`.
def write_catalogue(
    path: Path,
    funds: Iterable[Mapping[str, Any]],
    passages: Iterable[Mapping[str, Any]],
    meta: Mapping[str, str],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(_TABLES)
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        marks = ", ".join("?" * len(FUND_COLUMNS))
        for f in funds:
            con.execute(
                f"INSERT INTO funds VALUES ({marks})", [clean(f.get(c)) for c in FUND_COLUMNS]
            )
            words = " ".join(str(f.get(k) or "") for k in ("name", "share_class", "manager"))
            con.execute("INSERT INTO funds_fts VALUES (?, ?)", (f["isin"], clean(words)))
        con.executemany(
            "INSERT INTO passages (isin, page, section, text) VALUES (?, ?, ?, ?)",
            [(p["isin"], p["page"], p["section"], clean(p["text"])) for p in passages],
        )
        con.execute("INSERT INTO passages_fts (passages_fts) VALUES ('rebuild')")
        con.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
        con.commit()
    finally:
        con.close()
    tmp.replace(path)
