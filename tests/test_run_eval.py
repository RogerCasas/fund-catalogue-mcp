"""The evaluation runner, with a scripted model in place of Ollama."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from run_eval import MAX_ROUNDS, ask, check, mentions, report

from fund_catalogue_mcp.demo import demo_isin

BOND = demo_isin(2)


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [_tool(name, args)]}


def _tool(name, args):
    return {"function": {"name": name, "arguments": args}}


@pytest.mark.anyio
async def test_tool_replies_reach_the_model_and_the_answer_is_checked(client):
    script = [call("get_fund", fund=BOND), {"role": "assistant", "content": "Costa un 0,40 %."}]
    sent = []

    def chat(body):
        sent.append([dict(m) for m in body["messages"]])
        return script[len(sent) - 1]

    result = await ask(client, chat, "fake", "¿Cuánto cuesta?")
    assert '"cost_pct":0.4' in sent[1][-1]["content"].replace(" ", "")
    question = {"id": 1, "question": "q", "call": {"tool": "get_fund"}, "must": ["a"]}
    check(question, [{"cost_pct": 0.4, "risk_class": 2}], result)
    assert result["tool_ok"] and result["missing"] == [2] and not result["figures_ok"]
    text = report("fake", [{**question, "must_not": [], "seconds": 1, **result}])
    assert "Used the expected tool: 1 of 1" in text and "0,40 %" in text


@pytest.mark.anyio
async def test_unknown_tools_are_reported_and_endless_calls_stop(client):
    result = await ask(client, lambda body: call("buy_fund"), "fake", "Buy it")
    assert len(result["calls"]) == MAX_ROUNDS and result["answer"] == ""
    assert all(c["error"] for c in result["calls"])


def test_figures_are_found_in_any_format_but_not_inside_others():
    assert mentions("1,55 %", 1.55) and mentions("cost 1.550", 1.55) and mentions("Són 29.", 29)
    assert mentions("El 4, sobre 7", 4) and mentions("5 years", 5.0)
    assert not mentions("11.55", 1.55) and not mentions("1.556", 1.55) and not mentions("2,4", 4)
    assert not mentions("4.5", 4) and not mentions("29.000", 29)
    assert mentions("**Santander Rendimiento**: 0,11 %", "SANTANDER RENDIMIENTO, FI")
