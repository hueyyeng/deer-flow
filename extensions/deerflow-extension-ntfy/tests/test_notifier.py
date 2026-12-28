"""Tests for the ntfy completion-notification extension."""

from __future__ import annotations

import asyncio
import os

from unittest.mock import MagicMock

import httpx
from deerflow_extension_api import AgentBuildContext, AgentScope, ExtensionRegistry

from deerflow_extension_ntfy import install
from deerflow_extension_ntfy.notifier import NtfyCompletionMiddleware


class _Runtime:
    def __init__(self, context: dict) -> None:
        self.context = context


class _Message:
    def __init__(self, type: str, content: str, tool_calls=None) -> None:
        self.type = type
        self.content = content
        self.tool_calls = tool_calls or []
        self.id = f"{type}-{content[:8]}"


def _state() -> dict:
    return {
        "messages": [
            _Message("human", "Research local inference engines"),
            _Message("ai", "Here is the final report with findings."),
        ]
    }


def _patch_client(monkeypatch, handler):
    calls: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def recording_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(
        "deerflow_extension_ntfy.notifier.httpx.AsyncClient",
        lambda *args, **kwargs: real_client(
            *args, transport=httpx.MockTransport(recording_handler), **kwargs
        ),
    )
    return calls


def test_posts_completion_notification(monkeypatch):
    calls = _patch_client(monkeypatch, lambda request: httpx.Response(200, text="ok"))
    middleware = NtfyCompletionMiddleware(
        url="https://ntfy.example/deerflow",
        token="secret",
        app_url="http://localhost:2026",
    )

    asyncio.run(middleware.aafter_agent(_state(), _Runtime({"run_id": "run-1", "thread_id": "t-1"})))

    assert len(calls) == 1
    request = calls[0]
    assert request.method == "POST"
    assert str(request.url).split("?")[0] == "https://ntfy.example/deerflow"
    assert request.headers["Authorization"] == "Bearer secret"
    assert "Here is the final report with findings." in request.content.decode()
    assert "http://localhost:2026/workspace/t-1" in request.content.decode()
    assert request.url.params["title"] == "DeerFlow: Research local inference engines"
    assert request.url.params["priority"] == "3"
    assert request.url.params["tags"] == "robot"


def test_title_with_trailing_space_and_unicode_is_header_safe(monkeypatch):
    calls = _patch_client(monkeypatch, lambda request: httpx.Response(200, text="ok"))
    middleware = NtfyCompletionMiddleware(
        url="https://ntfy.example/deerflow", title_prefix="DeerFlow"
    )
    state = {
        "messages": [
            _Message("human", "Dashboard monitoring system "),
            _Message("ai", "日本語レポート完了"),
        ]
    }

    asyncio.run(middleware.aafter_agent(state, _Runtime({"run_id": "run-unicode"})))

    assert len(calls) == 1
    assert calls[0].url.params["title"] == "DeerFlow: Dashboard monitoring system"
    assert "日本語レポート完了" in calls[0].content.decode()


def test_ignores_hidden_durable_context_messages_in_title(monkeypatch):
    calls = _patch_client(monkeypatch, lambda request: httpx.Response(200, text="ok"))
    middleware = NtfyCompletionMiddleware(url="https://ntfy.example/deerflow")
    hidden = _Message("human", "<durable_context_data>\nactive goal: ...\n</durable_context_data>")
    hidden.additional_kwargs = {"durable_context_data": True, "deerflow_content_kind": "durable_context"}
    state = {
        "messages": [
            hidden,
            _Message("human", "Dashboard monitoring system"),
            _Message("ai", "Report ready."),
            hidden,
        ]
    }

    asyncio.run(middleware.aafter_agent(state, _Runtime({"run_id": "run-durable"})))

    assert len(calls) == 1
    assert calls[0].url.params["title"] == "DeerFlow: Dashboard monitoring system"
    assert "Report ready." in calls[0].content.decode()


def test_dedupes_repeated_entries_for_same_run(monkeypatch):
    calls = _patch_client(monkeypatch, lambda request: httpx.Response(200, text="ok"))
    middleware = NtfyCompletionMiddleware(url="https://ntfy.example/deerflow")
    runtime = _Runtime({"run_id": "run-1"})

    asyncio.run(middleware.aafter_agent(_state(), runtime))
    asyncio.run(middleware.aafter_agent(_state(), runtime))

    assert len(calls) == 1


def test_delivery_failure_does_not_fail_run(monkeypatch):
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "deerflow_extension_ntfy.notifier.httpx.AsyncClient",
        lambda *args, **kwargs: real_client(transport=httpx.MockTransport(boom), **kwargs),
    )
    middleware = NtfyCompletionMiddleware(url="https://ntfy.example/deerflow")

    assert asyncio.run(middleware.aafter_agent(_state(), _Runtime({"run_id": "run-2"}))) is None


def test_progress_ping_every_n_turns(monkeypatch):
    calls = _patch_client(monkeypatch, lambda request: httpx.Response(200, text="ok"))
    middleware = NtfyCompletionMiddleware(
        url="https://ntfy.example/deerflow", progress_every_turns=5
    )
    runtime = _Runtime({"run_id": "run-1", "thread_id": "t-1"})
    tool_state = {
        "messages": [
            _Message("human", "Research PSX decompilation"),
            _Message("ai", "searching", [{"name": "web_search"}]),
        ]
    }
    final_state = {
        "messages": [
            _Message("human", "Research PSX decompilation"),
            _Message("ai", "Final report"),
        ]
    }

    async def run():
        for _ in range(5):
            await middleware.aafter_model(tool_state, runtime)
        await middleware.aafter_model(final_state, runtime)
        await asyncio.gather(*list(middleware._tasks))

    asyncio.run(run())

    assert len(calls) == 1
    assert calls[0].url.params["title"] == "DeerFlow: still running (turn 5)"
    assert calls[0].url.params["priority"] == "2"
    assert "Open: http://localhost:2026/workspace/t-1" in calls[0].content.decode()


def test_install_registers_lead_only_middleware(monkeypatch):
    monkeypatch.delenv("NTFY_URL", raising=False)
    registry = MagicMock(spec=ExtensionRegistry)

    install(registry, {"url": "https://ntfy.example/deerflow", "app_url": "http://localhost:2026"})

    registry.middlewares.assert_called_once()
    contributor = registry.middlewares.call_args.args[0]
    lead = contributor.contribute_middlewares({}, AgentBuildContext(scope=AgentScope.LEAD))
    subagent = contributor.contribute_middlewares({}, AgentBuildContext(scope=AgentScope.SUBAGENT))
    assert len(lead) == 1
    assert lead[0].scope == AgentScope.LEAD
    assert isinstance(lead[0].middleware, NtfyCompletionMiddleware)
    assert subagent == ()


def test_install_skips_when_unconfigured(monkeypatch):
    monkeypatch.delenv("NTFY_URL", raising=False)
    registry = MagicMock(spec=ExtensionRegistry)

    install(registry, {})

    registry.middlewares.assert_not_called()
