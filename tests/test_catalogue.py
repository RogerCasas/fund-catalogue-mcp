import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from fund_catalogue_mcp import isin
from fund_catalogue_mcp.catalogue import (
    SORTS,
    Catalogue,
    CatalogueError,
    guess_sections,
    plain_words,
    words_found,
)
from fund_catalogue_mcp.demo import demo_funds, demo_isin, demo_passages, write_demo
from fund_catalogue_mcp.schema import clean, write_catalogue

BOND, BOND_SHORT, NORDIC, NO_PRICES = demo_isin(2), demo_isin(3), demo_isin(4), demo_isin(7)


def names(result):
    return [f.name for f in result.funds]


# --- ISIN -----------------------------------------------------------------------------------


def test_isin_check_digit_on_real_codes():
    # Outside truth: published ISINs (Apple, and funds from the CNMV register).
    for code in ("US0378331005", "ES0119199000", "IE00B03HD191", "LU0996182563"):
        assert isin.is_valid(code)
    assert not isin.is_valid("ES0119199001")


# --- search ---------------------------------------------------------------------------------


def test_search_ignores_accents_case_and_word_order(catalogue):
    assert names(catalogue.search("nordica BOLSA")) == ["DEMO Bolsa Nórdica"]


def test_filters_combine(catalogue):
    r = catalogue.search(asset_class="equity", max_cost_pct=1.0, max_risk_class=4)
    assert names(r) == ["DEMO Bolsa Mundial Índice", "DEMO Bolsa Sin Precios"]


def test_funds_missing_a_filtered_figure_are_counted_not_guessed(catalogue):
    r = catalogue.search(asset_class="equity", max_risk_class=7)
    assert "DEMO Bolsa Sin Riesgo Conocido" not in names(r)
    assert r.excluded_for_missing_data == 1
    # It fails the cost filter as well, so a missing risk class is not why it was left out.
    r = catalogue.search(asset_class="equity", max_risk_class=7, max_cost_pct=0.5)
    assert r.excluded_for_missing_data == 0


def test_pages_cover_everything_once(catalogue):
    for sort in SORTS:
        seen = [
            f.isin
            for start in range(0, 9, 3)
            for f in catalogue.search(sort_by=sort, limit=3, offset=start).funds
        ]
        assert len(seen) == len(set(seen)) == 8


@pytest.mark.parametrize("descending", [False, True])
def test_unknown_values_sort_last(catalogue, descending):
    r = catalogue.search(sort_by="risk", descending=descending)
    assert r.funds[-1].risk_class is None


def test_misspelt_name_gets_a_suggestion(catalogue):
    r = catalogue.search("demo bolsa nordisca")
    assert r.total_matches == 0 and r.did_you_mean[0] == "DEMO Bolsa Nórdica"


@pytest.mark.parametrize(
    "text", ['"', "a OR b", "name:x", "x*", "NEAR(a b)", "'; DROP TABLE funds; --", "(", "- ^ x"]
)
def test_query_syntax_in_text_is_just_text(catalogue, text):
    # Must neither crash nor act as an operator ("a OR b" would match nearly everything).
    try:
        assert catalogue.search(text).total_matches == 0
    except CatalogueError as e:
        assert "no letters or digits" in str(e)
    assert catalogue.info().funds == 8


# --- one fund -------------------------------------------------------------------------------


def test_wrong_isin_says_why(catalogue):
    with pytest.raises(CatalogueError, match="check digit"):
        catalogue.get("ES0119199001")
    with pytest.raises(CatalogueError, match="not in this catalogue"):
        catalogue.get("ES0119199000")


# --- compare --------------------------------------------------------------------------------


def test_compare_computes_extremes_ties_and_missing(catalogue):
    r = catalogue.compare([BOND, BOND_SHORT, NO_PRICES])
    metrics = {m.metric: m for m in r.metrics}
    assert metrics["cost_pct"].highest == [BOND, BOND_SHORT]
    assert metrics["cost_pct"].lowest == [NO_PRICES] and metrics["cost_pct"].gap == 0.1
    assert metrics["volatility_pct"].missing == [NO_PRICES]
    for expected in ("asset classes", "risk classes", "costs come", "No price history"):
        assert any(expected in c for c in r.cautions)


def test_compare_does_not_depend_on_order(catalogue):
    def facts(isins):
        ms = catalogue.compare(isins).metrics
        return {(m.metric, frozenset(m.lowest), frozenset(m.highest), m.gap) for m in ms}

    assert facts([BOND, NORDIC, BOND_SHORT]) == facts([BOND_SHORT, BOND, NORDIC])


def test_compare_same_fund_twice(catalogue):
    with pytest.raises(CatalogueError, match="two different"):
        catalogue.compare([BOND, BOND.lower()])


# --- documents ------------------------------------------------------------------------------


def test_excerpt_has_page_and_stays_in_its_own_fund(catalogue):
    r = catalogue.excerpts(BOND, query="indicador riesgo")
    assert r.excerpts[0].page == 2 and "2 en una escala" in r.excerpts[0].text
    assert all("nórdicos" not in e.text for e in r.excerpts)


def test_section_goes_first_without_hiding_better_matches(catalogue):
    r = catalogue.excerpts(NORDIC, query="gestora riesgo", section="default")
    assert [e.section for e in r.excerpts] == ["default", "risks"]


def test_filler_words_do_not_choose_the_passage(catalogue):
    r = catalogue.excerpts(NORDIC, query="qué pasa si la gestora quiebra")
    assert [e.section for e in r.excerpts] == ["default"]


def test_question_in_another_language_finds_the_section(catalogue):
    # The demo document is in Spanish and shares no word with these questions.
    assert catalogue.excerpts(NORDIC, query="manager bankruptcy").excerpts[0].section == "default"


def test_every_word_asked_for_beats_the_guessed_section():
    text = "¿Cuáles son los costes? No hay comisión de salida."
    assert words_found(plain_words("comisión de salida"), text) == 2
    assert guess_sections("How long to hold it, and the risk?") == ["holding", "risks"]
    assert guess_sections("La gestora no pot pagar") == ["default"]
    assert guess_sections("clientes ING") == []


def test_summary_gives_the_total_and_finds_funds_hidden_by_a_filter(catalogue):
    assert catalogue.search(limit=3).summary == "8 funds match. Shown here: 1 to 3."
    hidden = catalogue.search(text="Bolsa Nórdica", asset_class="bond")
    assert hidden.total_matches == 0 and NORDIC in hidden.summary and "equity" in hidden.summary
    assert catalogue.search(text="inexistente").summary == "No fund matches."


def test_a_section_the_document_lacks_gives_its_opening(catalogue):
    r = catalogue.excerpts(NORDIC, section="purpose", limit=1)
    assert (r.excerpts[0].page, r.excerpts[0].section) == (1, "product")


def test_a_name_works_like_an_isin_only_when_it_is_clear(catalogue):
    assert catalogue.find("demo bolsa nordica") == [NORDIC]
    assert catalogue.compare(["Bolsa Nórdica", BOND]).funds[0].isin == NORDIC
    with pytest.raises(CatalogueError, match="2 funds.*DEMO Renta Fija Corto Plazo: ZZ"):
        catalogue.find("Renta Fija")  # never picks one by itself
    with pytest.raises(CatalogueError, match="No fund.*may be different.*Nórdica"):
        catalogue.find("DEMO Bolsa Nordika")


def test_every_share_class_is_given_and_none_chosen(tmp_path):
    funds = demo_funds()
    funds[0] |= {"name": "DEMO Dos Clases, FI", "share_class": "A", "cost_pct": 0.2}
    funds[4] |= {"name": "DEMO Dos Clases, FI", "share_class": "B", "cost_pct": 0.9}
    path = tmp_path / "c.sqlite"
    write_catalogue(path, funds, demo_passages(), {"demo": "1"})
    cat = Catalogue(path)
    try:
        assert [(f.share_class, f.cost_pct) for f in cat.get_all("Dos Clases")] == [
            ("A", 0.2),
            ("B", 0.9),
        ]
        compared = cat.compare(["Dos Clases", "Bolsa Nórdica"])
        assert len(compared.funds) == 3 and "share class of Dos Clases" in compared.cautions[-1]
    finally:
        cat.close()


def test_limits_that_leave_nothing_say_how_far_off_they_are(catalogue):
    r = catalogue.search(asset_class="money_market", max_cost_pct=0.1)
    assert r.summary == "No fund matches. Without the limits, the lowest cost_pct is 0.2."


def test_smallest_fall_is_the_lowest(catalogue):
    r = catalogue.compare([BOND, NORDIC])
    fall = next(m for m in r.metrics if m.metric == "worst_fall_pct")
    assert (fall.lowest, fall.highest, fall.gap) == ([BOND], [NORDIC], 23.5)


def test_no_match_lists_sections(catalogue):
    with pytest.raises(CatalogueError, match="'es'.*product, risks, costs"):
        catalogue.excerpts(BOND, query="cryptocurrency")
    with pytest.raises(CatalogueError, match="no document"):
        catalogue.excerpts(BOND_SHORT, section="costs")


# --- the file itself ------------------------------------------------------------------------


def test_database_refuses_writes(catalogue):
    for sql in ("DELETE FROM funds", "UPDATE funds SET cost_pct = 0", "CREATE TABLE x (a)"):
        with pytest.raises(sqlite3.OperationalError):
            catalogue.con.execute(sql)


def test_other_catalogue_version_is_refused(tmp_path):
    path = write_demo(tmp_path / "c.sqlite")
    con = sqlite3.connect(path)
    con.execute("PRAGMA user_version = 99")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError, match="build_catalogue"):
        Catalogue(path)


def test_parallel_calls(catalogue):
    # Tools run on worker threads and share one connection.
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda i: catalogue.get(demo_isin(i % 8 + 1)).isin, range(400)))
    assert results == [demo_isin(i % 8 + 1) for i in range(400)]


def test_hidden_characters_are_removed():
    assert clean("Bol\u200bsa\u202e\x07\nNórdica") == "Bolsa\nNórdica"
