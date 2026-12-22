"""
What the server must never do to the computer it runs on.

PLAN
  Python reports sensitive actions (opening files, connecting, starting programs) to "audit
  hooks". The first test listens while every tool runs and fails if any of those happens. So if a
  later change, or an update of the MCP library, starts doing one, this test goes red.
"""

import random
import string
import subprocess
import sys

import pytest
from mcp import Client

from fund_catalogue_mcp.catalogue import CatalogueFile
from fund_catalogue_mcp.demo import demo_isin, write_demo
from fund_catalogue_mcp.server import build_server

BOND, NORDIC = demo_isin(2), demo_isin(4)
FORBIDDEN = (
    "socket.connect",
    "socket.bind",
    "socket.getaddrinfo",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.startfile",
    "os.remove",
    "os.rename",
    "ctypes.dlopen",
    "sqlite3.connect",
    "sqlite3.enable_load_extension",
    "open",
)
_seen: list[str] = []
_listening = False


def _hook(event, args):
    if _listening and event in FORBIDDEN:
        _seen.append(f"{event} {args!r}"[:200])


sys.addaudithook(_hook)  # Python has no way to remove one, hence the on/off flag


@pytest.mark.anyio
async def test_tools_touch_nothing_on_the_computer(client):
    global _listening
    calls = [
        ("search_funds", {"text": "bolsa"}),
        ("search_funds", {"text": "../../secret.txt"}),
        ("get_fund", {"isin": BOND}),
        ("compare_funds", {"isins": [BOND, NORDIC]}),
        ("get_document_excerpt", {"isin": BOND, "query": "file:///C:/Users"}),
        ("describe_catalogue", {}),
    ]
    for name, args in calls:  # once before listening: first use loads Python modules
        await client.call_tool(name, args)
    _seen.clear()
    _listening = True
    try:
        for name, args in calls:
            await client.call_tool(name, args)
    finally:
        _listening = False
    assert _seen == []


def test_the_hook_really_listens(tmp_path):
    global _listening
    _seen.clear()
    _listening = True
    try:
        (tmp_path / "x").write_text("x")
    finally:
        _listening = False
    assert _seen


# Random junk made of the pieces that break parsers. Seeded, so a failure can be repeated.
@pytest.mark.anyio
async def test_junk_input_never_crashes_or_leaks(client):
    rng = random.Random(1)
    pieces = [
        '"', "'", "\\", "\x00", "*", " OR ", "--", ";", "(", ")", "NEAR", "../", "%", "{}", "\n",
        "\u202e", "' UNION SELECT", "$(id)", "`id`", "^", ":", "💣", *string.printable,
    ]  # fmt: skip
    for _ in range(300):
        junk = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 8)))[:100]
        tool, args = rng.choice(
            [
                ("search_funds", {"text": junk}),
                ("search_funds", {junk: junk}),
                ("search_funds", {"offset": rng.choice([2**70, -1, 1.5, junk])}),
                ("get_fund", {"isin": junk}),
                ("get_document_excerpt", {"isin": BOND, "query": junk}),
            ]
        )
        result = await client.call_tool(tool, args)
        # An unplanned crash shows up as exactly this text, with no reason after it.
        assert result.content[0].text.strip() != f"Error executing tool {tool}", (tool, args)


@pytest.mark.anyio
@pytest.mark.parametrize("damaged", [False, True])
async def test_unusable_file_is_explained_then_works_once_built(tmp_path, damaged):
    path = tmp_path / "private-folder" / "c.sqlite"
    path.parent.mkdir()
    if damaged:
        path.write_bytes(b"not a database" * 50)
    file = CatalogueFile(path)
    async with Client(await build_server(file.open)) as c:
        before = await c.call_tool("describe_catalogue", {})
        assert before.is_error and "build_catalogue.py" in before.content[0].text
        assert "private-folder" not in before.content[0].text  # the path stays in the log
        path.unlink(missing_ok=True)  # on Windows this fails if the bad file was left open
        write_demo(path)
        after = await c.call_tool("describe_catalogue", {})
        assert not after.is_error
    file.close()


def test_the_real_command_starts_without_a_catalogue(tmp_path):
    done = subprocess.run(
        [sys.executable, "-m", "fund_catalogue_mcp", "--catalogue", str(tmp_path / "none.sqlite")],
        stdin=subprocess.DEVNULL,  # no app on the other side, so it stops at once
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0 and done.stdout == ""
    assert "Cannot open the catalogue" in done.stderr and "Traceback" not in done.stderr
