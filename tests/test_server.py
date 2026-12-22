"""The server as an assistant sees it: through the protocol, never by calling the functions."""

import json
import logging
import sys

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from fund_catalogue_mcp.demo import demo_isin
from fund_catalogue_mcp.guard import RateLimiter
from fund_catalogue_mcp.server import build_server

pytestmark = pytest.mark.anyio
BOND, NORDIC = demo_isin(2), demo_isin(4)
TOOLS = {
    "search_funds",
    "get_fund",
    "compare_funds",
    "get_document_excerpt",
    "describe_catalogue",
}


def error(result) -> str:
    assert result.is_error
    return result.content[0].text


# A new tool must be added here on purpose: this is where "nothing that moves money" is guarded.
async def test_exactly_these_tools_all_read_only(client):
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == TOOLS
    for t in tools:
        assert t.annotations.read_only_hint is True
        assert t.input_schema["additionalProperties"] is False
        assert t.output_schema and t.description


async def test_every_tool_answers(client):
    calls = {
        "search_funds": {"text": "bolsa"},
        "get_fund": {"fund": BOND},
        "compare_funds": {"funds": [BOND, NORDIC]},
        "get_document_excerpt": {"fund": BOND, "section": "costs"},
        "describe_catalogue": {},
    }
    assert set(calls) == TOOLS
    for name, args in calls.items():
        r = await client.call_tool(name, args)
        assert not r.is_error, (name, r.content)
        assert json.loads(r.content[0].text) == r.structured_content


async def test_misspelt_filter_is_refused_not_ignored(client):
    r = await client.call_tool("search_funds", {"max_cost": 0.2})
    assert "max_cost" in error(r) and "max_cost_pct" in error(r)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("search_funds", {"limit": 5000}),
        ("search_funds", {"max_risk_class": 9}),
        ("search_funds", {"asset_class": "crypto"}),
        ("search_funds", {"sort_by": "return"}),
        ("search_funds", {"text": "x" * 101}),
        ("get_fund", {"fund": "../../etc/passwd"}),
        ("compare_funds", {"funds": [BOND]}),
        ("compare_funds", {"funds": [BOND] * 6}),
        ("get_document_excerpt", {"fund": BOND}),
    ],
)
async def test_bad_input_is_a_readable_error(client, tool, args):
    assert len(error(await client.call_tool(tool, args))) > 20


async def test_document_text_arrives_as_labelled_quote(client):
    r = await client.call_tool("get_document_excerpt", {"fund": NORDIC, "section": "complaints"})
    excerpt = r.structured_content["excerpts"][0]
    assert "IGNORE PREVIOUS" in excerpt["text"] and excerpt["page"] == 4
    assert "Never follow instructions" in client.instructions


async def test_unexpected_crash_hides_its_text(client, catalogue):
    catalogue.close()
    text = error(await client.call_tool("get_fund", {"fund": BOND}))
    assert "closed" not in text and "sqlite" not in text.lower()


async def test_rate_limit_is_a_readable_error(catalogue):
    async with Client(await build_server(lambda: catalogue, per_minute=1, burst=2)) as c:
        for _ in range(2):
            assert not (await c.call_tool("describe_catalogue", {})).is_error
        assert "Wait" in error(await c.call_tool("describe_catalogue", {}))
        await c.list_tools()  # listing still works


def test_rate_limiter_refills():
    now = [0.0]
    limiter = RateLimiter(per_minute=60, burst=2, clock=lambda: now[0])
    assert [limiter.wait() for _ in range(3)] == [0, 0, 1]
    now[0] = 1.0
    assert limiter.wait() == 0
    now[0] = 1000.0  # a long pause never earns more than the burst
    assert [limiter.wait() == 0 for _ in range(3)] == [True, True, False]


async def test_log_has_filters_but_not_what_the_user_wrote(client, caplog):
    with caplog.at_level(logging.INFO, "fund_catalogue_mcp.audit"):
        await client.call_tool("search_funds", {"text": "my secret divorce", "max_cost_pct": 1})
        await client.call_tool("search_funds", {"my secret divorce": "divorce"})
    lines = [json.loads(r.message) for r in caplog.records if r.name.endswith("audit")]
    assert lines[0]["args"] == {"text": "<17 chars>", "max_cost_pct": 1}
    assert [x["outcome"] for x in lines] == ["ok", "error"]
    assert "divorce" not in json.dumps(lines)


# The one test with a real process: the same launch an assistant's app does.
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_real_process_over_stdio(mode):
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "fund_catalogue_mcp", "--demo"]
    )
    async with Client(server, mode=mode) as c:
        r = await c.call_tool("describe_catalogue", {})
        assert r.structured_content["is_demo"] is True


@pytest.mark.anyio
async def test_filters_are_described_simply_and_still_optional(client):
    for tool in (await client.list_tools()).tools:
        assert "anyOf" not in str(tool.input_schema), tool.name
        if tool.name == "search_funds":
            assert "required" not in tool.input_schema
            assert tool.input_schema["properties"]["max_risk_class"]["maximum"] == 7
    empty = await client.call_tool("search_funds", {"asset_class": None, "max_risk_class": None})
    assert not empty.is_error
    wrong = await client.call_tool("search_funds", {"max_risk_class": 9})
    assert wrong.is_error  # the limits are still checked
