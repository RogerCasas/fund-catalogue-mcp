"""The build step on tiny copies of the two inputs, with the same columns as the real ones."""

import csv
import json
import sqlite3

import pytest

from fund_catalogue_mcp.build import _asset_class, build
from fund_catalogue_mcp.catalogue import Catalogue

COLUMNS = (
    "isin subfund_name class_name fund_name manager manager_group asset_class category currency "
    "aum ter entry_fee_max exit_fee_max mrm ret_1y ret_3y_ann ret_ann years vol_ann max_drawdown "
    "start end class_source label_trusted"
).split()
IN_UNIVERSE, OTHER_CLASS, FOREIGN = "ES0119207001", "ES0119199000", "IE00B03HD191"


def store_row(isin, **changes):
    row = dict(
        isin=isin, subfund_name="COMPARTIMENTO 0", class_name="CLASE 0", fund_name="FONDO A, FI",
        manager="M", manager_group="G", asset_class="bond", category="Renta Fija Euro",
        currency="EUR", aum=5e7, ter=0.31, entry_fee_max=0.0, exit_fee_max=2.0, mrm=2,
        ret_1y=0.0312, ret_3y_ann=0.02, ret_ann=0.015, years=5.0, vol_ann=0.0234,
        max_drawdown=-0.081, start="2021-08-31", end="2026-08-31",
        class_source="cnmv", label_trusted=1,
    )  # fmt: skip
    return row | changes


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, rows[0].keys())
        w.writeheader()
        w.writerows(rows)


@pytest.fixture
def built(tmp_path):
    store = tmp_path / "funds.sqlite"
    con = sqlite3.connect(store)
    tables = {
        "universe": [store_row(IN_UNIVERSE)],
        "class_metrics": [
            store_row(IN_UNIVERSE),
            store_row(OTHER_CLASS, class_name="C", subfund_name="FONDO A/ LARGO PLAZO", years=3.4),
        ],
    }
    for table, rows in tables.items():
        con.execute(f"CREATE TABLE {table} ({', '.join(COLUMNS)})")
        marks = ", ".join("?" * len(COLUMNS))
        con.executemany(
            f"INSERT INTO {table} VALUES ({marks})", [[r[c] for c in COLUMNS] for r in rows]
        )
    con.commit()
    con.close()

    docs = tmp_path / "docs"
    docs.mkdir()
    fund = dict(share_class="", manager="M", kid_lang="es", kid_date="2025-12-31", rhp_years="2")
    url = "https://example.com/kid"
    write_csv(
        docs / "manifest.csv",
        [
            dict(fund_id="F1", fund="A", isin=IN_UNIVERSE, category="x", sri="3", source_url=url)
            | fund,
            dict(fund_id="F2", fund="B", isin=OTHER_CLASS, category="x", sri="4", source_url="")
            | fund,
            dict(fund_id="F3", fund="World Index", isin=FOREIGN, category="index MSCI World",
                 sri="4", source_url="") | fund,
            dict(fund_id="F4", fund="No KID", isin="IE00BYX5NX33", category="x", sri="",
                 source_url="") | fund,
        ],
    )  # fmt: skip
    kid = dict(entry_fee="none", exit_fee="none", performance_fee="none")
    write_csv(
        docs / "kid_fields.csv",
        [dict(fund_id=f"F{i}", ongoing_costs_pct="0.18") | kid for i in (1, 2, 3)],
    )
    chunk = {"isin": IN_UNIVERSE, "page": 1, "section": "costs", "text": "Costes: 0,31 %"}
    (docs / "chunks.jsonl").write_text(json.dumps(chunk) + "\n", encoding="utf-8")

    before = store.read_bytes()
    summary = build(store, docs, tmp_path / "out" / "catalogue.sqlite")
    assert store.read_bytes() == before  # inputs are never changed
    cat = Catalogue(tmp_path / "out" / "catalogue.sqlite")
    yield cat, summary
    cat.close()


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Ordinary fund: what the CNMV says it invests in, even if it swings like equity.
        ({}, ("bond", "official_category")),
        # Umbrella sub-fund: the category may be copied from a sibling, so keep the estimate.
        ({"subfund_name": "ANDROMEDA"}, ("equity", "name_or_prices")),
        ({"label_trusted": 0}, ("equity", "name_or_prices")),
        ({"category": None, "class_source": "name"}, ("equity", "name_or_prices")),
        (
            {"category": "Global", "class_source": "cnmv+volatility"},
            ("global", "official_category"),
        ),
    ],
)
def test_official_category_beats_estimate(changes, expected):
    row = store_row("X", asset_class="equity", class_source="volatility (label inconsistent)")
    assert _asset_class(row | changes) == expected


def test_document_risk_wins_and_cnmv_cost_wins(built):
    fund = built[0].get(IN_UNIVERSE)
    assert (fund.risk_class, fund.risk_source) == (3, "fund_document")
    assert (fund.cost_pct, fund.cost_source) == (0.31, "cnmv_ter")
    assert fund.exit_fee == "none"  # the document's, not the store's "up to 2 %"


def test_fractions_become_percent(built):
    fund = built[0].get(IN_UNIVERSE)
    assert (fund.return_1y_pct, fund.volatility_pct, fund.worst_fall_pct) == (3.12, 2.34, 8.1)


def test_names_and_short_history(built):
    assert built[0].get(IN_UNIVERSE).name == "FONDO A, FI"
    other = built[0].get(OTHER_CLASS)
    assert (other.name, other.share_class) == ("FONDO A, FI / LARGO PLAZO", "C")
    assert other.return_5y_pct_per_year is None  # only 3.4 years of prices


def test_foreign_fund_has_document_figures_only(built):
    fund = built[0].get(FOREIGN)
    assert (fund.asset_class, fund.cost_source) == ("equity", "fund_document")
    assert fund.volatility_pct is None and fund.has_document is False  # no passages for it


def test_summary(built):
    assert built[1]["funds"] == 3 and built[1]["with a document"] == 1
