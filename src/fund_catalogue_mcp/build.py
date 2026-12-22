"""
Build the real catalogue from the two earlier projects' local data.

PLAN
  1. portfolio-builder's store (funds.sqlite) gives ~1,000 Spanish funds: names, costs, size,
     returns, volatility and an estimated risk class. All computed there from CNMV open data.
  2. fund-doc-assistant's data folder gives the funds with a key information document (KID): the
     official risk class, holding period, fees, and the document text split into passages.
  3. Merge by ISIN. When both have a figure:
       risk class → the document's (it is the official one; ours was one class low in 3 of 15);
       cost       → the CNMV's (same method for all funds; 0.01–0.03 points from the document's).
  Both inputs are only read. Nothing is downloaded.
"""

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from fund_catalogue_mcp.schema import write_catalogue

# fund-doc-assistant describes each fund in free words; the first matching rule gives the class.
# Only used for funds that portfolio-builder's store doesn't know (mostly Irish and Luxembourg).
CATEGORY_RULES = [
    (r"guaranteed", "guaranteed"),
    (r"money market", "money_market"),
    (r"mixed fixed income|conservative mixed", "mixed_bond"),
    (r"bond|fixed income", "bond"),
    (r"flexible", "global"),
    (r"fund of funds", "global"),
    (r"equity|msci|s&p|nikkei", "equity"),
]
SOURCES = [
    "CNMV open data (prices, costs, size, categories), processed by portfolio-builder",
    "Funds' key information documents (KIDs), processed by fund-doc-assistant",
]
LIMITS = [
    "One share class per fund, except where a fund's document is for another class.",
    "Left out: funds with under 3 years of prices or under EUR 10 million, and most guaranteed, "
    "fixed-maturity and non-euro funds.",
    "asset_class groups the official CNMV categories. 'global' means flexible, with no fixed mix. "
    "Where asset_class_source is name_or_prices there was no reliable category and it is an "
    "estimate.",
    "Risk classes marked estimated_from_prices are our own calculation, not the official figure.",
    "Returns and volatility are past figures after the fund's own costs.",
]


# GOAL:   open portfolio-builder's store without any chance of changing it.
# HOW:    read-only mode. A store in WAL mode needs to create a side file even to read, which
#         fails in a read-only folder; if no unfinished writes are pending, "immutable" avoids it.
# RESULT: a connection that can only read.
def open_store(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.execute("SELECT 1 FROM universe LIMIT 1").fetchone()
    except sqlite3.OperationalError as e:
        con.close()
        wal = path.with_name(path.name + "-wal")
        if "no such table" in str(e):
            raise SystemExit("The store has no 'universe' table: run build_metrics.py") from e
        if wal.exists() and wal.stat().st_size:
            raise
        con = sqlite3.connect(f"{uri}&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _pct(fraction: float | None) -> float | None:
    return None if fraction is None else round(fraction * 100, 2)


def _fee(maximum: float | None) -> str | None:
    if maximum is None:
        return None
    return "none" if maximum == 0 else f"up to {maximum:g} %"


# GOAL:   a readable name. The CNMV calls a fund without sub-funds "X, FI" + "COMPARTIMENTO 0" and
#         a single class "CLASE 0"; those say nothing, while real sub-fund and class names do.
def _names(row: sqlite3.Row) -> tuple[str, str | None]:
    sub, cls = (row["subfund_name"] or "").strip(), (row["class_name"] or "").strip()
    name = row["fund_name"].strip()
    base = re.sub(r",? *F\.?I\.?$", "", name)
    sub = sub.removeprefix(base).lstrip(" /-")  # "X/ Y" inside fund "X, FI" → "Y"
    if sub and not re.fullmatch(r"COMPARTIMENTO \d+", sub, re.I) and sub not in name:
        name = f"{name} / {sub}"
    return name, None if re.fullmatch(r"(CLASE \d+)?", cls, re.I) else cls


OFFICIAL_CLASSES = {
    "Renta Fija Euro": "bond",
    "Renta Fija Internacional": "bond",
    "Renta Fija Mixta Euro": "mixed_bond",
    "Renta Fija Mixta Internacional": "mixed_bond",
    "Renta Variable Mixta Euro": "mixed_equity",
    "Renta Variable Mixta Internacional": "mixed_equity",
    "Renta Variable Euro": "equity",
    "Renta Variable Internacional": "equity",
    "Global": "global",
}


# GOAL:   the asset class someone would expect from what the fund invests in.
# HOW:    portfolio-builder overrides the CNMV category when prices behave differently, and splits
#         "Global" funds by volatility. That is right for building portfolios, but here it called
#         a 7-10 year government bond fund "mixed equity". A catalogue should repeat
#         the official category, so those two overrides are undone. They stay for sub-funds of an
#         umbrella, where the CNMV file is known to copy one sub-fund's category to all.
# RESULT: (asset class, where it comes from).
def _asset_class(r: sqlite3.Row) -> tuple[str, str]:
    if r["class_source"] == "cnmv":
        return r["asset_class"], "official_category"
    official = OFFICIAL_CLASSES.get(r["category"] or "")
    single = re.fullmatch(r"(COMPARTIMENTO \d+)?", (r["subfund_name"] or "").strip(), re.I)
    overridden = r["class_source"] in ("cnmv+volatility", "volatility (label inconsistent)")
    if official and overridden and r["label_trusted"] and (single or official == "global"):
        return official, "official_category"
    return r["asset_class"], "name_or_prices"


def _from_store(r: sqlite3.Row) -> dict[str, Any]:
    name, share_class = _names(r)
    asset_class, asset_class_source = _asset_class(r)
    return {
        "isin": r["isin"],
        "name": name,
        "share_class": share_class,
        "manager": r["manager"],
        "manager_group": r["manager_group"],
        "asset_class": asset_class,
        "asset_class_source": asset_class_source,
        "official_category": r["category"],
        "currency": r["currency"],
        "size_eur": round(r["aum"]) if r["aum"] and (r["currency"] or "EUR") == "EUR" else None,
        "cost_pct": None if r["ter"] is None else round(r["ter"], 2),
        "cost_source": None if r["ter"] is None else "cnmv_ter",
        "entry_fee": _fee(r["entry_fee_max"]),
        "exit_fee": _fee(r["exit_fee_max"]),
        "risk_class": r["mrm"],
        "risk_source": None if r["mrm"] is None else "estimated_from_prices",
        "return_1y_pct": _pct(r["ret_1y"]),
        "return_3y_pct_per_year": _pct(r["ret_3y_ann"]),
        # ret_ann covers whatever history there is (2 to 5 years): only call it 5-year if it is.
        "return_5y_pct_per_year": _pct(r["ret_ann"]) if r["years"] >= 4.95 else None,
        "volatility_pct": _pct(r["vol_ann"]),
        # Stored as -0.081. Shown as 8.1, so "lowest" in a comparison means the smallest fall.
        "worst_fall_pct": None if r["max_drawdown"] is None else abs(_pct(r["max_drawdown"])),
        "prices_from": r["start"],
        "prices_to": r["end"],
    }


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# GOAL:   add what a fund's document says.
# HOW:    document figures win for risk, fees and holding period; the cost only fills a gap.
def _add_document(fund: dict[str, Any], m: dict[str, str], k: dict[str, str]) -> None:
    fund.update(
        entry_fee=k["entry_fee"],
        exit_fee=k["exit_fee"],
        performance_fee=k["performance_fee"],
        recommended_holding_years=float(m["rhp_years"]) if m["rhp_years"] else None,
        doc_language=m["kid_lang"],
        doc_date=m["kid_date"] or None,
        doc_url=m["source_url"] if m["source_url"].startswith("https://") else None,
    )
    if m["sri"]:
        fund.update(risk_class=int(m["sri"]), risk_source="fund_document")
    if fund.get("cost_pct") is None and k["ongoing_costs_pct"]:
        fund.update(cost_pct=float(k["ongoing_costs_pct"]), cost_source="fund_document")


def build(store: Path, documents: Path, out: Path) -> dict[str, int]:
    con = open_store(store)
    funds = {r["isin"]: _from_store(r) for r in con.execute("SELECT * FROM universe")}
    from_store = len(funds)

    figures = {r["fund_id"]: r for r in _read_csv(documents / "kid_fields.csv")}
    manifest = [m for m in _read_csv(documents / "manifest.csv") if m["fund_id"] in figures]
    for m in manifest:
        isin = m["isin"]
        if isin not in funds:
            # Outside the universe (another share class, or too small), but the store may still
            # have its prices.
            row = con.execute("SELECT * FROM class_metrics WHERE isin = ?", [isin]).fetchone()
            if row is not None:
                funds[isin] = _from_store(row)
            else:
                rule = next((c for p, c in CATEGORY_RULES if re.search(p, m["category"], re.I)), "")
                if not rule:
                    raise SystemExit(f"No asset class rule fits '{m['category']}' ({m['fund']})")
                funds[isin] = {
                    "isin": isin,
                    "name": m["fund"],
                    "share_class": m["share_class"] or None,
                    "manager": m["manager"],
                    "asset_class": rule,
                    "asset_class_source": "fund_document",
                }
        _add_document(funds[isin], m, figures[m["fund_id"]])
    con.close()

    documented = {m["isin"] for m in manifest}
    passages = []
    with (documents / "chunks.jsonl").open(encoding="utf-8") as f:
        for line in f:
            p = json.loads(line)
            if p["isin"] in documented:
                passages.append(p)

    prices_to = max(f["prices_to"] for f in funds.values() if f.get("prices_to"))
    meta = {
        "demo": "0",
        "prices_to": prices_to,
        "sources": "\n".join(SOURCES),
        "limits": "\n".join(LIMITS),
    }
    write_catalogue(out, funds.values(), passages, meta)
    return {
        "funds": len(funds),
        "from the store's universe": from_store,
        "with a document": len({p["isin"] for p in passages}),
        "passages": len(passages),
    }
