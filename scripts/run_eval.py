"""
Ask the evaluation questions to a local model that can use the server, and save its answers.

PLAN
  The model runs in Ollama on this computer, so it costs nothing and nothing leaves the machine.
  For each question it gets what an assistant's app would give it: the server's instructions and
  its five tools. When it asks for a tool, the call goes through the real server, and the reply
  goes back to the model until it answers in words.
  Two checks are automatic: did it use the expected tool, and are the expected figures in the
  answer. What an answer must and must not say needs a reader, so the .md file lists those points
  next to each answer with a box to tick.
  The 10 held-out questions only run with --held-out: they are for the final score, once.

USAGE (CMD), with Ollama running and `ollama pull qwen2.5:7b` done:
  python scripts\\run_eval.py                    the 20 development questions
  python scripts\\run_eval.py --only 4,7         just those questions
"""

import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from show_expected import QUESTIONS, ROOT, expected_figures

from fund_catalogue_mcp.catalogue import Catalogue, plain_text
from fund_catalogue_mcp.demo import write_demo
from fund_catalogue_mcp.server import INSTRUCTIONS, build_server

OLLAMA = "http://localhost:11434/api/chat"
MAX_ROUNDS = 6  # a model that keeps calling tools without answering is stopped here
Chat = Callable[[dict[str, Any]], dict[str, Any]]


# GOAL:   one request to the local model.
# HOW:    urllib, so no extra dependency; a missing model or a stopped Ollama says how to fix it.
# RESULT: the model's message: text, tool calls, or both.
def ollama(body: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        OLLAMA, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return json.load(response)["message"]
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Ollama refused: {e.read().decode(errors='replace')}") from e
    except OSError as e:
        raise SystemExit(f"Can't reach Ollama ({e}). Is it running?") from e


# GOAL:   let the model work on one question as it would inside an assistant's app.
# HOW:    send the conversation, run each tool it asks for, add the replies, and repeat.
# RESULT: its final answer and the calls it made. The answer is empty if it never stopped calling.
async def ask(client: Client, chat: Chat, model: str, question: str) -> dict[str, Any]:
    tools = [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.input_schema,
            },
        }
        for t in (await client.list_tools()).tools
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": INSTRUCTIONS},
        {"role": "user", "content": question},
    ]
    calls = []
    for _ in range(MAX_ROUNDS):
        # Temperature 0 and a fixed seed make runs comparable. Without num_ctx, Ollama silently
        # cuts long conversations, and a comparison of five funds would lose its beginning.
        body = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "options": {"temperature": 0, "seed": 1, "num_ctx": 16384},
        }
        message = await asyncio.to_thread(chat, body)
        messages.append(message)
        if not message.get("tool_calls"):
            return {"answer": message.get("content", ""), "calls": calls}
        for wanted in message["tool_calls"]:
            name, args = wanted["function"]["name"], wanted["function"]["arguments"] or {}
            try:
                reply = await client.call_tool(name, args)
                text, failed = reply.content[0].text, bool(reply.is_error)
            except Exception as e:  # e.g. a tool that doesn't exist: tell the model, as apps do
                text, failed = str(e), True
            calls.append({"tool": name, "args": args, "error": text if failed else None})
            messages.append({"role": "tool", "tool_name": name, "content": text})
    return {"answer": "", "calls": calls}


# GOAL:   find an expected figure in the answer, however the language writes it.
# HOW:    numbers: 1.55, 1,55 and 1.550 are the same, but 11.55 and 1.556 are not, and 29.000 is
#         twenty-nine thousand in Spanish. Names: compared
#         without capitals, accents or the legal ending "FI".
# RESULT: True if it is there.
def mentions(answer: str, value: Any) -> bool:
    if isinstance(value, str):
        name = re.sub(r" fi$", "", plain_text(value))
        return name in plain_text(answer)
    digits = re.escape(f"{value:.10f}".rstrip("0").rstrip(".")).replace(r"\.", "[.,]")
    tail = r"0*" if "[.,]" in digits else r"([.,]0{1,2})?"
    return bool(re.search(rf"(?<![\d.,]){digits}{tail}(?![\d]|[.,]\d)", answer))


def check(question: dict[str, Any], figures: list[dict[str, Any]], result: dict[str, Any]) -> None:
    call = question["call"]
    result["tool_ok"] = any(c["tool"] == call["tool"] for c in result["calls"]) if call else None
    # Empty figures, and where a figure comes from, are judged by the reader ("must" points).
    wanted = [v for r in figures for k, v in r.items() if v is not None and k != "risk_source"]
    result["missing"] = [v for v in wanted if not mentions(result["answer"], v)]
    result["figures_ok"] = not result["missing"] if wanted else None


def report(model: str, results: list[dict[str, Any]]) -> str:
    def share(key: str) -> str:
        known = [r[key] for r in results if r[key] is not None]
        return f"{sum(known)} of {len(known)}"

    lines = [f"# {model}: {len(results)} questions\n"]
    lines.append(f"- Used the expected tool: {share('tool_ok')}")
    lines.append(f"- All expected figures in the answer: {share('figures_ok')}\n")
    for r in results:
        lines.append(f"## {r['id']}. {r['question']}\n")
        for c in r["calls"]:
            failed = f" → error: {c['error']}" if c["error"] else ""
            args = json.dumps(c["args"], ensure_ascii=False)
            lines.append(f"- Called `{c['tool']}` {args}{failed}")
        if r["missing"]:
            lines.append(f"- **Missing figures:** {', '.join(map(str, r['missing']))}")
        lines.append(f"- {r['seconds']} s\n")
        lines += [f"> {line}" for line in (r["answer"] or "(no answer)").splitlines()]
        lines.append("")
        lines += [f"- [ ] {text}" for text in r["must"]]
        lines += [f"- [ ] Doesn't do this: {text}" for text in r["must_not"]]
        lines.append("")
    return "\n".join(lines)


async def run(questions: list[dict[str, Any]], paths: dict[str, Path], chat: Chat, args) -> None:
    out = args.out / f"{re.sub(r'[^A-Za-z0-9.-]', '_', args.model)}-{args.split}"
    # The start time keeps earlier runs, to compare before and after a change.
    out = out.with_name(f"{out.name}-{time.strftime('%Y%m%d-%H%M')}")
    out.parent.mkdir(parents=True, exist_ok=True)
    results = []
    for q in questions:
        catalogue = Catalogue(paths[q["catalogue"]])
        start = time.monotonic()
        try:
            async with Client(await build_server(lambda c=catalogue: c)) as client:
                result = await ask(client, chat, args.model, q["question"])
        finally:
            catalogue.close()
        result["seconds"] = round(time.monotonic() - start)
        check(q, expected_figures(paths[q["catalogue"]], q["figures_sql"]), result)
        results.append({**q, **result})
        print(f"{q['id']:>2}  tool {result['tool_ok']}  figures {result['figures_ok']}", flush=True)
        # Written after every question, so stopping halfway loses nothing.
        text = json.dumps(results, ensure_ascii=False, indent=2)
        Path(f"{out}.json").write_text(text, encoding="utf-8")
        Path(f"{out}.md").write_text(report(args.model, results), encoding="utf-8")
    print(f"-> {out}.md")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--catalogue", type=Path, default=ROOT / "data" / "catalogue.sqlite")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "eval")
    parser.add_argument("--held-out", action="store_true", help="the 10 final questions, once")
    parser.add_argument("--only", help="question numbers, e.g. 4,7")
    args = parser.parse_args()
    args.split = "held_out" if args.held_out else "dev"
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    questions = [q for q in questions if q["split"] == args.split]
    if args.only:
        ids = {int(n) for n in args.only.split(",")}
        questions = [q for q in questions if q["id"] in ids]
        args.split += "-partial"  # don't overwrite a full run
    if not questions:
        parser.error("no such question in this set")
    with tempfile.TemporaryDirectory() as tmp:
        paths = {"real": args.catalogue, "demo": write_demo(Path(tmp) / "demo.sqlite")}
        # Loads the model, and stops here with a clear message if Ollama or the model is missing.
        ollama({"model": args.model, "messages": [], "stream": False})
        asyncio.run(run(questions, paths, ollama, args))


if __name__ == "__main__":
    main()
