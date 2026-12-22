"""
The checks around every tool call.

PLAN
  The MCP specification says a server MUST validate inputs, rate limit calls and sanitise outputs.
  Types and ranges are checked by the SDK from the tool signatures. This middleware adds the rest,
  in one place, so that a new tool gets it without anyone remembering to add it:
    1. unknown arguments are refused (the SDK ignores them silently: a filter the assistant
       misspelt would look applied when it wasn't);
    2. a rate limit;
    3. a cap on the size of an answer;
    4. one log line per call.
  Refusals are tool errors, not protocol errors, so the assistant can read them and correct itself.
"""

import json
import logging
import time
from collections.abc import Callable
from typing import Any

from mcp.server import MethodHandler, MethodMiddleware, ServerRequestContext
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    Result,
    TextContent,
)

audit = logging.getLogger("fund_catalogue_mcp.audit")

MAX_RESULT_CHARS = 40_000
# Free text can hold something personal ("funds for my divorce settlement"), so the log keeps its
# length and not its words. Everything else is a filter value.
PRIVATE_ARGS = {"text", "query", "fund", "funds"}


class RateLimiter:
    """Token bucket: `burst` calls at once, refilled at `per_minute`."""

    def __init__(
        self, per_minute: float, burst: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.rate, self.burst, self.clock = per_minute / 60, burst, clock
        self.tokens, self.last = float(burst), clock()

    # GOAL:   may this call go ahead?
    # HOW:    add the tokens earned since the last call (never above burst), then spend one.
    # RESULT: 0 if allowed, else the seconds to wait.
    def wait(self) -> float:
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens >= 1:
            self.tokens -= 1
            return 0.0
        return (1 - self.tokens) / self.rate


def refusal(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(text=message)], is_error=True)


class Guard(MethodMiddleware):
    def __init__(self, limiter: RateLimiter) -> None:
        self.limiter = limiter
        self.allowed: dict[str, set[str]] = {}  # tool → argument names; filled by the server

    # GOAL:   publish the strictness too, so assistants know extra arguments are refused.
    async def on_list_tools(
        self,
        ctx: ServerRequestContext[Any],
        params: PaginatedRequestParams,
        call_next: MethodHandler[PaginatedRequestParams, ListToolsResult],
    ) -> ListToolsResult:
        result = await call_next(ctx, params)
        for tool in result.tools:
            tool.input_schema = {**tool.input_schema, "additionalProperties": False}
        return result

    async def on_call_tool(
        self,
        ctx: ServerRequestContext[Any],
        params: CallToolRequestParams,
        call_next: MethodHandler[CallToolRequestParams, Result],
    ) -> Result:
        start = time.perf_counter()
        outcome = "crash"
        try:
            result = await self._checked(ctx, params, call_next)
            failed = isinstance(result, CallToolResult) and result.is_error
            outcome = "error" if failed else "ok"
            return result
        finally:
            args = {
                k: f"<{len(str(v))} chars>" if k in PRIVATE_ARGS else v
                for k, v in (params.arguments or {}).items()
                if k in self.allowed.get(params.name, set())
            }
            ms = round((time.perf_counter() - start) * 1000, 1)
            line = {"tool": params.name[:64], "args": args, "outcome": outcome, "ms": ms}
            audit.info(json.dumps(line, ensure_ascii=True, default=str)[:2000])

    async def _checked(
        self,
        ctx: ServerRequestContext[Any],
        params: CallToolRequestParams,
        call_next: MethodHandler[CallToolRequestParams, Result],
    ) -> Result:
        seconds = self.limiter.wait()
        if seconds:
            return refusal(f"Too many calls. Wait {seconds:.0f} s and try again.")
        allowed = self.allowed.get(params.name)
        unknown = sorted(set(params.arguments or {}) - allowed) if allowed is not None else []
        if unknown:
            return refusal(
                f"Unknown argument: {', '.join(unknown)[:200]}. {params.name} accepts: "
                f"{', '.join(sorted(allowed or [])) or 'no arguments'}."
            )
        result = await call_next(ctx, params)
        if isinstance(result, CallToolResult):
            size = sum(len(b.text) for b in result.content if isinstance(b, TextContent))
            if size > MAX_RESULT_CHARS:
                return refusal("The answer is too long. Ask for fewer funds or excerpts.")
        return result
