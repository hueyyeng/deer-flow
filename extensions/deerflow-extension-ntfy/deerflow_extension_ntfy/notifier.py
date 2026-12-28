"""Best-effort ntfy push notification when a lead-agent run completes."""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any

import httpx
from deerflow_extension_api import (
    MESSAGE_CONTENT_KIND_KEY,
    AgentBuildContext,
    AgentScope,
    ExtensionData,
    MiddlewarePlacement,
    Placement,
)
from langchain.agents.middleware import AgentMiddleware

logger = logging.getLogger(__name__)


def _block_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in ("text", "output_text"):
                parts.append(str(block.get("text") or ""))
        return "\n".join(part for part in parts if part)
    return ""


def _message_text(message: Any) -> str:
    if isinstance(message, dict):
        return _block_text(message.get("content"))
    return _block_text(getattr(message, "content", None))


def _message_role(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("role") or "")
    return str(getattr(message, "type", "") or "")


def _additional_kwargs(message: Any) -> dict[str, Any]:
    if isinstance(message, dict):
        kwargs = message.get("additional_kwargs")
    else:
        kwargs = getattr(message, "additional_kwargs", None)
    return kwargs if isinstance(kwargs, dict) else {}


_INJECTED_KINDS = frozenset(
    {
        "durable_context",
        "middleware_injection",
        "memory",
        "image_payload",
        "skill_body",
    }
)


def _is_hidden_message(message: Any) -> bool:
    """Skip framework-injected HumanMessages that carry no user prompt."""
    kwargs = _additional_kwargs(message)
    if kwargs.get("durable_context_data") or kwargs.get("hide_from_ui"):
        return True
    if kwargs.get(MESSAGE_CONTENT_KIND_KEY) in _INJECTED_KINDS:
        return True
    return _message_text(message).lstrip().startswith("<durable_context_data>")


def _active_user_text(state: dict[str, Any]) -> str:
    """Return the latest genuine user prompt, not hidden durable-context blocks."""
    for message in reversed(state.get("messages") or []):
        if _message_role(message) in ("human", "user") and not _is_hidden_message(message):
            text = _message_text(message).strip()
            if text:
                return text
    return ""


def _last_assistant_text(state: dict[str, Any]) -> str:
    for message in reversed(state.get("messages") or []):
        if _message_role(message) in ("ai", "assistant") and not _is_hidden_message(message):
            text = _message_text(message).strip()
            if text:
                return text
    return ""


class NtfyCompletionMiddleware(AgentMiddleware):
    """Post one ntfy message when the lead agent finishes a run."""

    def __init__(
        self,
        *,
        url: str,
        token: str | None = None,
        app_url: str = "http://localhost:2026",
        title_prefix: str = "DeerFlow",
        preview_chars: int = 400,
        timeout_seconds: float = 5.0,
    ) -> None:
        self.url = url
        self.token = token
        self.app_url = app_url.rstrip("/")
        self.title_prefix = title_prefix
        self.preview_chars = preview_chars
        self.timeout_seconds = timeout_seconds
        self._seen: OrderedDict[str, None] = OrderedDict()

    def _dedupe_key(self, state: dict[str, Any], runtime: Any) -> str | None:
        context = getattr(runtime, "context", None)
        if isinstance(context, dict):
            run_id = context.get("run_id")
            if isinstance(run_id, str) and run_id:
                return f"run:{run_id}"
            thread_id = context.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                messages = state.get("messages") or []
                if messages:
                    last_id = getattr(messages[-1], "id", None) or (
                        messages[-1].get("id") if isinstance(messages[-1], dict) else None
                    )
                    return f"thread:{thread_id}:{last_id or 'final'}"
        return None

    def _build_notification(self, state: dict[str, Any], runtime: Any) -> tuple[str, str]:
        question = _active_user_text(state).splitlines()[0].strip()
        title = f"{self.title_prefix}: {question[:60]}" if question else f"{self.title_prefix} run complete"

        answer = _last_assistant_text(state)
        lines: list[str] = []
        if answer:
            preview = " ".join(answer.split())
            lines.append(preview[: self.preview_chars])
            if len(preview) > self.preview_chars:
                lines.append("…")
        else:
            lines.append("Run finished without a text answer.")

        context = getattr(runtime, "context", None)
        thread_id = context.get("thread_id") if isinstance(context, dict) else None
        if isinstance(thread_id, str) and thread_id and self.app_url:
            lines.append(f"Open: {self.app_url}/workspace/{thread_id}")

        return title, "\n".join(lines)

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        if not isinstance(state, dict):
            return None
        key = self._dedupe_key(state, runtime)
        if key is not None:
            if key in self._seen:
                return None
            self._seen[key] = None
            while len(self._seen) > 256:
                self._seen.popitem(last=False)

        title, body = self._build_notification(state, runtime)
        # ntfy query parameters carry metadata (title/priority/tags) with full
        # UTF-8 URL encoding, and the plain body is the message. This avoids
        # HTTP header restrictions (h11 rejects trailing whitespace; httpx
        # headers are ASCII-only) without relying on JSON-body parsing.
        params = {"title": title[:250].strip(), "priority": 3, "tags": "robot"}
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(
                    self.url, content=body, params=params, headers=headers
                )
                response.raise_for_status()
        except Exception:
            logger.warning("ntfy notification failed (best effort)", exc_info=True)
        return None


class NtfyMiddlewareContributor:
    def __init__(self, middleware: NtfyCompletionMiddleware) -> None:
        self._middleware = middleware

    def contribute_middlewares(
        self,
        app_store: ExtensionData,
        ctx: AgentBuildContext,
    ) -> Sequence[MiddlewarePlacement]:
        if not (ctx.scope & AgentScope.LEAD):
            return ()
        return (
            MiddlewarePlacement(
                self._middleware,
                Placement.STANDARD,
                AgentScope.LEAD,
            ),
        )
