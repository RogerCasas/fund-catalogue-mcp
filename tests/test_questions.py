"""The evaluation questions are well formed: a typo in them would look like a model's mistake."""

import json
from collections import Counter
from pathlib import Path

import jsonschema
import pytest

FILE = Path(__file__).resolve().parents[1] / "evals" / "questions.json"
QUESTIONS = json.loads(FILE.read_text(encoding="utf-8"))


def test_thirty_questions_ten_of_them_held_out():
    assert [q["id"] for q in QUESTIONS] == list(range(1, 31))
    assert Counter(q["split"] for q in QUESTIONS) == {"dev": 20, "held_out": 10}
    assert {q["lang"] for q in QUESTIONS} == {"ca", "es", "en"}
    assert all(q["figures_sql"] or q["must"] for q in QUESTIONS)


@pytest.mark.anyio
async def test_every_expected_call_fits_its_tool(client):
    schemas = {t.name: t.input_schema for t in (await client.list_tools()).tools}
    for q in QUESTIONS:
        if call := q["call"]:
            schema = schemas[call["tool"]]
            jsonschema.validate(call["args"], schema)
            assert set(call["args"]) <= set(schema["properties"]), q["id"]


def test_every_figures_query_runs(catalogue):
    for q in QUESTIONS:
        if q["figures_sql"]:
            catalogue.con.execute(q["figures_sql"])
