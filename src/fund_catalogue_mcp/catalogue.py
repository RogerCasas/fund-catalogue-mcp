"""
Reading the catalogue: every query the tools can make.

PLAN
  1. The file is opened read-only by SQLite itself (mode=ro + query_only), so "this server can't
     change anything" is enforced by the database, not promised by the code.
  2. Values always travel as SQL parameters; the only text placed in a query comes from fixed
     dictionaries in this file.
  3. All sorting, filtering and arithmetic happens here. The AI assistant receives finished
     figures and never has to calculate (the rule from the two earlier projects).
  Errors the assistant can fix (unknown ISIN, no document) raise CatalogueError with a message
  that says what to do next.
"""

import datetime as dt
import difflib
import logging
import re
import sqlite3
import sys
import threading
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fund_catalogue_mcp import isin as isin_rules
from fund_catalogue_mcp.models import (
    AssetClassCount,
    CatalogueInfo,
    Comparison,
    DocumentExcerpts,
    DocumentInfo,
    Excerpt,
    Fund,
    FundSummary,
    MetricComparison,
    SearchResult,
)
from fund_catalogue_mcp.schema import SCHEMA_VERSION


class CatalogueError(Exception):
    """A request the assistant can correct. The message is written for it to read."""


# Unknown values go last whichever way the list is sorted; the ISIN makes ties repeatable.
SORTS = {
    "name": "name COLLATE NOCASE",
    "cost": "cost_pct",
    "risk": "risk_class",
    "volatility": "volatility_pct",
    "size": "size_eur",
}
COMPARED = [
    "cost_pct",
    "risk_class",
    "volatility_pct",
    "worst_fall_pct",
    "return_1y_pct",
    "return_3y_pct_per_year",
    "return_5y_pct_per_year",
    "recommended_holding_years",
    "size_eur",
]
MAX_COMPARED = 5
MAX_LIMIT = 20
log = logging.getLogger(__name__)
WORD_RE = re.compile(r"\w+")
# Words that say nothing about the subject, in the languages people ask in. On real documents
# "qué pasa si la gestora quiebra" ranked a passage about costs first, because of "si" and "la".
STOPWORDS = set(
    """a al and are as com como con cual cuál de del does el els en es esta este for fondo fons fund
    ha hay hi how i if in is it la las les lo los me mi no not of on or para pasa per por puc
    puede puedo que qué què què quina quin se si sobre su the this to un una what y""".split()
)


# GOAL:   turn free text into a safe full-text query.
# HOW:    FTS5 has its own query language (AND, NEAR, *, quotes, column filters). Keeping only the
#         words and putting each in quotes means nothing typed can act as an operator. The final *
#         lets "monetar" match "monetario".
# RESULT: '"cobas"* AND "renta"*', or None if the text holds no words.
def fts_query(text: str, joiner: str, skip: set[str] = frozenset()) -> str | None:
    words = [w for w in WORD_RE.findall(text) if w.lower() not in skip][:20]
    return f" {joiner} ".join(f'"{w}"*' for w in words) or None


PLAIN_STOPWORDS = {
    "".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c))
    for w in STOPWORDS
}

# The law fixes the sections of a key information document, so most questions belong to one of them.
# Per section: how people ask for it in Spanish, Catalan or English (no accents, start of word),
# and the words the documents themselves use, in Spanish and in English.
TOPICS: dict[str, tuple[str, str]] = {
    "default": (
        r"insolv|quiebr|quebr|fallid|bankrup|(no pued\w*|no pot|cannot|can t|unable to) pa(y|gar)",
        "insolvencia pagar insolvency unable",
    ),
    "complaints": (r"reclam|quej|queix|complain", "reclamar reclamación complain complaint"),
    "costs": (r"cost|comis|gasto|despes|fee|charge", "costes comisión costs fees"),
    "holding": (
        r"manten|holding|period\w* recom|termini|plazo|horizon|retir|early|earlier|how long",
        "mantenimiento mantener recomendado holding",
    ),
    "risks": (
        r"ries|risc|risk|sri|e?scenari|tension|stress|estres|perd|lose",
        "riesgo escenario risk scenario",
    ),
    "product": (
        r"objeti|objecti|politic|polic|dirigi|adreca|intended|minorista|retail|indice|index"
        r"|divid|acumul|accumul|distribu",
        "objetivo inversión índice minorista objective index retail",
    ),
}


# GOAL:   compare text without caring about capitals, accents or punctuation.
# RESULT: "¿Comisión de salida?" → "comision de salida".
def plain_text(text: str) -> str:
    split = unicodedata.normalize("NFKD", text.lower())
    return " ".join(WORD_RE.findall("".join(c for c in split if not unicodedata.combining(c))))


def plain_words(text: str) -> set[str]:
    return set(plain_text(text).split()) - PLAIN_STOPWORDS


# GOAL:   how many of the user's words a passage contains, each counted once.
# HOW:    match the start of words, like the full-text search does.
# RESULT: 2 for "indicador riesgo" in a passage about the risk indicator, but 1 in the bare heading
#         "¿Qué riesgos corro?", which BM25 alone puts first because it is so short.
def words_found(words: set[str], text: str) -> int:
    padded = f" {plain_text(text)}"
    return sum(f" {w}" in padded for w in words)


# GOAL:   recognise which sections of the document a question is about.
# HOW:    lower case, no accents, single spaces; then look for each topic at the start of a word.
# RESULT: sections in the order the question mentions them; empty if it matches none.
def guess_sections(query: str) -> list[str]:
    plain = plain_text(query)
    found = {name: re.search(rf"\b({asked})", plain) for name, (asked, _) in TOPICS.items()}
    return sorted((n for n, m in found.items() if m), key=lambda n: found[n].start())


class Catalogue:
    def __init__(self, path: Path) -> None:
        if not path.is_file():
            raise FileNotFoundError(f"No catalogue at {path}")
        # Tools run on worker threads and share this connection. Python's sqlite3 breaks if two
        # threads use the same cached statement at once (a test caught it: "API misuse"), so every
        # query goes through _rows(), one at a time. Queries take about a millisecond.
        self.lock = threading.Lock()
        self.con = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False
        )
        try:
            self._prepare(path)
        except Exception:
            self.con.close()  # or Windows keeps the bad file locked and it can't be rebuilt
            raise

    def _prepare(self, path: Path) -> None:
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA query_only = ON")
        # If someone hands over a doctored catalogue file, don't run functions hidden in its schema.
        self.con.execute("PRAGMA trusted_schema = OFF")
        version = self.con.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            raise RuntimeError(
                f"{path} has catalogue version {version}, this server needs {SCHEMA_VERSION}: "
                "run scripts/build_catalogue.py again"
            )
        self.meta = {r["key"]: r["value"] for r in self.con.execute("SELECT * FROM meta")}
        self.documented = {r[0] for r in self.con.execute("SELECT DISTINCT isin FROM passages")}

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.con.execute(sql, params).fetchall()

    def close(self) -> None:
        self.con.close()

    # GOAL:   funds that meet every filter given, one page at a time.
    # HOW:    each filter adds one condition with its value as a parameter. A fund without the
    #         figure being filtered on can't be said to pass, so it is left out and counted.
    # RESULT: SearchResult with the total, so the assistant knows if it is seeing only a part.
    def search(
        self,
        text: str | None = None,
        asset_class: str | None = None,
        max_risk_class: int | None = None,
        max_cost_pct: float | None = None,
        max_volatility_pct: float | None = None,
        min_size_eur: float | None = None,
        only_with_document: bool = False,
        sort_by: str = "name",
        descending: bool = False,
        limit: int = 10,
        offset: int = 0,
    ) -> SearchResult:
        where, params = ["1"], []
        if text and text.strip():
            candidate = text.strip().upper()
            if isin_rules.ISIN_RE.fullmatch(candidate):
                where.append("isin = ?")
                params.append(candidate)
            else:
                query = fts_query(text, "AND")
                if query is None:
                    raise CatalogueError("The search text has no letters or digits.")
                where.append("isin IN (SELECT isin FROM funds_fts WHERE funds_fts MATCH ?)")
                params.append(query)
        if asset_class:
            where.append("asset_class = ?")
            params.append(asset_class)
        if only_with_document:
            where.append("isin IN (SELECT isin FROM passages)")

        numeric = [
            ("risk_class", "<=", max_risk_class),
            ("cost_pct", "<=", max_cost_pct),
            ("volatility_pct", "<=", max_volatility_pct),
            ("size_eur", ">=", min_size_eur),
        ]
        active = [(col, op, v) for col, op, v in numeric if v is not None]
        base, base_params = " AND ".join(where), list(params)
        for col, op, value in active:
            where.append(f"{col} {op} ?")
            params.append(value)
        condition = " AND ".join(where)

        total = self._count(condition, params)
        # "Missing" = passes every known figure, but at least one filtered figure is unknown.
        excluded = 0
        if active:
            known_ok = " AND ".join(f"({c} IS NULL OR {c} {op} ?)" for c, op, _ in active)
            unknown = " OR ".join(f"{c} IS NULL" for c, _, _ in active)
            excluded = self._count(
                f"{base} AND {known_ok} AND ({unknown})", base_params + [v for *_, v in active]
            )

        order = SORTS[sort_by]
        direction = "DESC" if descending else "ASC"
        rows = self._rows(
            f"SELECT * FROM funds WHERE {condition} "
            f"ORDER BY {order.split()[0]} IS NULL, {order} {direction}, isin LIMIT ? OFFSET ?",
            [*params, min(limit, MAX_LIMIT), offset],
        )
        return SearchResult(
            total_matches=total,
            returned=len(rows),
            offset=offset,
            funds=[self._summary(r) for r in rows],
            excluded_for_missing_data=excluded,
            summary=self._search_summary(total, len(rows), offset, text)
            + (self._nearest(base, base_params, active) if active and total == 0 else ""),
            did_you_mean=self._close_names(text) if text and total == 0 else [],
            data_to=self.meta.get("prices_to"),
        )

    # GOAL:   say in words what a model could misread in the numbers.
    # HOW:    two cases seen in the first evaluation: 10 funds shown were reported as the total, and
    #         a wrong asset class made a fund that is here look missing, so a search by name that
    #         finds nothing is repeated without the other filters.
    # RESULT: "15 funds match. Shown here: 1 to 10."
    def _search_summary(self, total: int, returned: int, offset: int, text: str | None) -> str:
        if returned:
            return f"{total} funds match. Shown here: {offset + 1} to {offset + returned}."
        if total:
            return f"{total} funds match, but none from position {offset + 1} on."
        query = fts_query(text, "AND") if text else None
        by_name = query and self._rows(
            "SELECT name, isin, asset_class FROM funds WHERE isin IN "
            "(SELECT isin FROM funds_fts WHERE funds_fts MATCH ?) ORDER BY name, isin LIMIT 5",
            [query],
        )
        if by_name:
            found = "; ".join(f"{r['name']} ({r['isin']}, {r['asset_class']})" for r in by_name)
            return (
                f"In the catalogue, but left out by the other filters: {found}. "
                "Search again with only the name."
            )
        return "No fund matches."

    # GOAL:   when limits leave nothing, say how far off they are.
    # HOW:    for each limit, the lowest (or for size the highest) figure among the funds that meet
    #         the other, non-numeric filters. The evaluated model twice asked for "0.1 % or less"
    #         when the user wanted the cheapest, and then reported that there were none.
    # RESULT: " Without the limits, the lowest cost_pct is 0.11."
    def _nearest(self, base: str, params: Sequence[Any], active: Sequence[tuple]) -> str:
        parts = []
        for column, op, _ in active:
            pick, word = ("min", "lowest") if op == "<=" else ("max", "highest")
            value = self._rows(f"SELECT {pick}({column}) FROM funds WHERE {base}", params)[0][0]
            if value is not None:
                parts.append(f"the {word} {column} is {value}")
        return f" Without the limits, {', '.join(parts)}." if parts else ""

    # GOAL:   find the fund an assistant means, by ISIN or by name.
    # HOW:    an ISIN is used as it is. A name must point to one fund: first the full name, then
    #         funds with all its words. Share classes of that fund have the same name and different
    #         costs, so all of them are returned; we never choose one. If different funds fit, the
    #         assistant gets the list.
    # RESULT: one ISIN per share class, or an error that says what to do next. Before this, the
    #         evaluated model invented ISINs or asked the user for them.
    def find(self, fund: str) -> list[str]:
        if isin_rules.ISIN_RE.fullmatch(fund.strip().upper()):
            return [fund.strip().upper()]
        query = fts_query(fund, "AND")
        rows = query and self._rows(
            "SELECT isin, name, share_class, cost_pct FROM funds WHERE isin IN "
            "(SELECT isin FROM funds_fts WHERE funds_fts MATCH ?) ORDER BY name, isin",
            [query],
        )
        if not rows:
            close = "; ".join(self._close_names(fund))
            raise CatalogueError(
                "No fund in the catalogue has that name."
                + (f" Similar names, which may be different funds: {close}." if close else "")
            )
        exact = [r for r in rows if _bare_name(r["name"]) == _bare_name(fund)]
        rows = exact or rows
        if len({_bare_name(r["name"]) for r in rows}) == 1:
            return [r["isin"] for r in rows]
        shown = "; ".join(
            f"{r['name']}{', ' + r['share_class'] if r['share_class'] else ''}: {r['isin']}"
            for r in rows[:5]
        )
        raise CatalogueError(
            f"{len(rows)} funds fit that name. Call again with the ISIN of the one meant, and tell "
            f"the user which one it is. {shown}"
            + ("; and more: use search_funds." if len(rows) > 5 else ".")
        )

    # RESULT: the fund, once per share class in the catalogue
    def get_all(self, fund: str) -> list[Fund]:
        return [self.get(isin) for isin in self.find(fund)]

    def get(self, isin: str) -> Fund:
        isin = isin.strip().upper()
        rows = self._rows("SELECT * FROM funds WHERE isin = ?", [isin])
        if not rows:
            if not isin_rules.is_valid(isin):
                raise CatalogueError(
                    f"{isin} is not a valid ISIN (its check digit is wrong). Do not guess ISINs: "
                    "use the fund's name instead."
                )
            raise CatalogueError(
                f"{isin} is a valid ISIN but is not in this catalogue. It may be another share "
                "class of a listed fund: search by the fund's name with search_funds."
            )
        return self._fund(rows[0])

    # GOAL:   put 2–5 funds side by side with the comparing already done.
    # HOW:    for each figure at least two funds have: who is lowest, who is highest, the gap.
    #         Then write down what makes the figures not quite comparable.
    # RESULT: Comparison. "Lowest/highest" on purpose, never "best": what is better depends on
    #         the person, and saying it would be advice.
    def compare(self, funds_asked: Sequence[str]) -> Comparison:
        classes = {f: self.find(f) for f in funds_asked}
        unique = list(dict.fromkeys(isin for found in classes.values() for isin in found))
        if len(unique) < 2:
            raise CatalogueError("Give at least two different funds to compare.")
        if len(unique) > MAX_COMPARED:
            raise CatalogueError(
                f"With all their share classes that makes {len(unique)} funds, and the limit is "
                f"{MAX_COMPARED}. Compare fewer, or give the ISIN of one class of each."
            )
        funds = [self.get(i) for i in unique]
        metrics = []
        for name in COMPARED:
            values = {f.isin: v for f in funds if (v := getattr(f, name)) is not None}
            if len(values) < 2:
                continue
            low, high = min(values.values()), max(values.values())
            metrics.append(
                MetricComparison(
                    metric=name,
                    lowest=[i for i, v in values.items() if v == low],
                    highest=[i for i, v in values.items() if v == high],
                    gap=round(high - low, 2),
                    missing=[f.isin for f in funds if f.isin not in values],
                )
            )
        cautions = _cautions(funds)
        if several := [f for f, found in classes.items() if len(found) > 1]:
            cautions.append(
                f"Every share class of {', '.join(several)} is included, and each gap is between "
                "the lowest and the highest of all. To use one class, give its ISIN."
            )
        return Comparison(funds=funds, metrics=metrics, cautions=cautions)

    # GOAL:   the passages of a fund's document that answer a question, with their page.
    # HOW:    words → full-text ranking (BM25) inside this one document. A requested section goes
    #         first but does not exclude the others when there is also a query: in two-column
    #         documents the section label is sometimes wrong (seen in fund-doc-assistant).
    # RESULT: verbatim excerpts; an error that lists the sections if nothing fits.
    def excerpts(
        self, fund_asked: str, query: str | None = None, section: str | None = None, limit: int = 3
    ) -> DocumentExcerpts:
        found = self.get_all(fund_asked)
        fund = next((f for f in found if f.document), found[0])  # the class the document is for
        if fund.document is None:
            raise CatalogueError(
                f"There is no document for {fund.name} in the catalogue. Its figures are in "
                "get_fund. Use only_with_document in search_funds to find funds that have one."
            )
        guessed = [section] if section else guess_sections(query or "")
        # Search the user's words first, then the documents' own words for that topic, so a Catalan
        # question also matches a Spanish document. Mixed in one search, the added words drowned the
        # user's: "exit fee" found the general costs passage instead of the one on exit fees.
        extra = " ".join(TOPICS[g][1] for g in guessed if g in TOPICS and not section)
        own = fts_query(query, "OR", STOPWORDS) if query else None
        rows: list[sqlite3.Row] = []
        if own:
            found: list[sqlite3.Row] = []
            for match in filter(None, [own, fts_query(extra, "OR")]):
                more = self._rows(
                    "SELECT p.id, p.page, p.section, p.text FROM passages_fts "
                    "JOIN passages p ON p.id = passages_fts.rowid "
                    "WHERE passages_fts MATCH ? AND p.isin = ? "
                    "ORDER BY p.section IS NOT ?, bm25(passages_fts), p.id",
                    [match, fund.isin, section],
                )
                found += [r for r in more if r not in found]
            # 1. Passages with every word asked for. They beat the guess because two-column PDFs
            #    often file a passage under the wrong section: exit fees turn up in "holding".
            # 2. The guessed section, which leads for long questions or another language, where no
            #    passage has every word.
            # 3. More of the user's words, then the BM25 order, which sorting keeps for ties.
            asked = plain_words(query) - plain_words(fund.name)

            def rank(r: sqlite3.Row) -> tuple[bool, bool, bool, int]:
                n = words_found(asked, r["text"])
                other = section is not None and r["section"] != section
                return other, n < len(asked), r["section"] not in guessed, -n

            rows = sorted(found, key=rank)[:limit]
        elif not section:
            raise CatalogueError("Give a query, a section, or both.")
        if not rows and guessed:  # no word matches, but the topic is known: give its section
            rows = self._rows(
                "SELECT id, page, section, text FROM passages WHERE isin = ? AND section = ? "
                "ORDER BY id LIMIT ?",
                [fund.isin, guessed[0], limit],
            )
        if not rows and section and not own:
            # Not every document has every section labelled. Its opening says what it is and who can
            # buy it, which is more use than an error; each passage shows its real section.
            rows = self._rows(
                "SELECT id, page, section, text FROM passages WHERE isin = ? ORDER BY id LIMIT ?",
                [fund.isin, limit],
            )
        if not rows:
            raise CatalogueError(
                f"Nothing found. The document is in '{fund.document.language}': write the query in "
                "that language, or ask for one of its sections: "
                f"{', '.join(fund.document.sections)}."
            )
        return DocumentExcerpts(
            isin=fund.isin,
            fund=fund.name,
            share_class=fund.share_class,
            language=fund.document.language,
            document_date=fund.document.date,
            source_url=fund.document.source_url,
            excerpts=[Excerpt(page=r["page"], section=r["section"], text=r["text"]) for r in rows],
        )

    def info(self) -> CatalogueInfo:
        counts = self._rows(
            "SELECT asset_class, count(*) AS funds FROM funds GROUP BY 1 ORDER BY 2 DESC, 1"
        )
        return CatalogueInfo(
            is_demo=self.meta.get("demo") == "1",
            funds=self._count("1", []),
            funds_with_document=len(self.documented),
            asset_classes=[AssetClassCount(**dict(r)) for r in counts],
            prices_to=self.meta.get("prices_to"),
            sources=self.meta.get("sources", "").split("\n"),
            limits=self.meta.get("limits", "").split("\n"),
        )

    def _count(self, condition: str, params: list[Any]) -> int:
        return self._rows(f"SELECT count(*) FROM funds WHERE {condition}", params)[0][0]

    def _summary(self, row: sqlite3.Row) -> FundSummary:
        data = {k: row[k] for k in FundSummary.model_fields if k != "has_document"}
        return FundSummary(**data, has_document=row["isin"] in self.documented)

    def _fund(self, row: sqlite3.Row) -> Fund:
        document = None
        if row["isin"] in self.documented:
            sections = self._rows(
                "SELECT section FROM passages WHERE isin = ? GROUP BY section ORDER BY min(id)",
                [row["isin"]],
            )
            document = DocumentInfo(
                language=row["doc_language"],
                date=row["doc_date"],
                source_url=row["doc_url"],
                sections=[s[0] for s in sections if s[0] not in ("header", "unknown")],
            )
        data = {k: row[k] for k in Fund.model_fields if k not in ("has_document", "document")}
        return Fund(**data, has_document=document is not None, document=document)

    # GOAL:   help with a misspelt name ("Covas Renta").
    # HOW:    compare the text with every fund name by similarity; only runs when nothing matched.
    # RESULT: up to three real names.
    def _close_names(self, text: str) -> list[str]:
        names = {r[0].lower(): r[0] for r in self._rows("SELECT name FROM funds")}
        found = difflib.get_close_matches(text.lower(), names, n=3, cutoff=0.6)
        return [names[n] for n in found]


# RESULT: "COBAS RENTA, FI" and "Cobas Renta" → "cobas renta"
def _bare_name(name: str) -> str:
    return re.sub(r" fi$", "", plain_text(name))


# GOAL:   do the price periods differ enough to matter?
# HOW:    compare the earliest and latest start, and the earliest and latest end. A few days apart
#         is only a different holiday calendar.
def _periods_differ(funds: Sequence[Fund], days: int = 31) -> bool:
    for attribute in ("prices_from", "prices_to"):
        dates = [dt.date.fromisoformat(d) for f in funds if (d := getattr(f, attribute))]
        if dates and (max(dates) - min(dates)).days > days:
            return True
    return False


def _cautions(funds: Sequence[Fund]) -> list[str]:
    out = []
    if len({f.asset_class for f in funds}) > 1:
        out.append("The funds invest in different asset classes, so their risks differ by design.")
    if len({f.risk_source for f in funds if f.risk_source}) > 1:
        out.append(
            "Some risk classes come from the fund's document and others are estimated from "
            "prices. Estimates can differ from the official class by one."
        )
    if len({f.cost_source for f in funds if f.cost_source}) > 1:
        out.append("Some costs come from CNMV reports and others from the fund's document.")
    if _periods_differ(funds):
        out.append("Returns, volatility and worst fall cover different periods.")
    if len({f.currency for f in funds if f.currency}) > 1:
        out.append("The funds are in different currencies.")
    missing = [f.name for f in funds if f.prices_to is None]
    if missing:
        out.append(f"No price history for: {', '.join(missing)}.")
    return out


UNAVAILABLE = (
    "The fund catalogue on this computer can't be opened: its file is missing, damaged or from "
    "another version. No fund data is available, so don't answer from memory. Ask the user to run "
    "this in the fund-catalogue-mcp folder and then ask again: "
    "{command}. The app's log for this server has the details."
)
BUILD_COMMAND = (
    r".venv\Scripts\python scripts\build_catalogue.py"
    if sys.platform == "win32"
    else ".venv/bin/python scripts/build_catalogue.py"
)


class CatalogueFile:
    """The catalogue named in the start command, opened when it is first needed.

    GOAL:   a missing file is explained in the chat, instead of "Server disconnected".
    HOW:    the server starts anyway. While the file can't be opened, each call tries again and
            answers with the command that builds it; the path and the reason only go to the log.
    RESULT: once the user has built the file, the next question works without a restart.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.catalogue: Catalogue | None = None

    def open(self) -> Catalogue:
        with self.lock:
            if self.catalogue is None:
                try:
                    self.catalogue = Catalogue(self.path)
                except (OSError, RuntimeError, sqlite3.DatabaseError) as e:
                    log.error("Cannot open the catalogue: %s", e)
                    raise CatalogueError(UNAVAILABLE.format(command=BUILD_COMMAND)) from None
            return self.catalogue

    def close(self) -> None:
        if self.catalogue:
            self.catalogue.close()
