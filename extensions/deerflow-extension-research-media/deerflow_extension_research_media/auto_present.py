"""Auto-register research deliverables into the thread's artifacts channel.

The model can be stopped by a turn/token budget before it remembers to call
``present_files``. This lead-only middleware runs after every model turn and
merges any newly saved figures, PDFs, or reports in the user-scoped outputs
directory into ``values.artifacts``, so they always appear in the Artifacts
panel even when a run ends abruptly.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from deerflow.config.paths import VIRTUAL_PATH_PREFIX, get_paths
from deerflow_extension_api import (
    AgentBuildContext,
    AgentScope,
    ExtensionData,
    MiddlewarePlacement,
    Placement,
)
from langchain.agents.middleware import AgentMiddleware

VIRTUAL_OUTPUTS = f"{VIRTUAL_PATH_PREFIX}/outputs"
_DELIVERABLE_PREFIXES = ("research_fig_", "research_doc_")
_DELIVERABLE_SUFFIXES = (".md", ".pdf", ".png", ".webp", ".jpg", ".jpeg")


def _outputs_dir(thread_id: str | None, user_id: str | None) -> Path:
    paths = get_paths()
    key = thread_id or "research-media"
    return paths.sandbox_outputs_dir(key, user_id=user_id)


def _deliverable_paths(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    found: list[str] = []
    for path in directory.iterdir():
        if not path.is_file() or path.name.startswith("."):
            continue
        is_deliverable = path.name.startswith(_DELIVERABLE_PREFIXES) or (
            path.suffix.lower() in _DELIVERABLE_SUFFIXES
            and not path.name.startswith("web_search-")
            and not path.name.startswith("ext_community_research_m_")
        )
        if is_deliverable:
            found.append(f"{VIRTUAL_OUTPUTS}/{path.name}")
    return sorted(found)


class ArtifactsAutoPresentMiddleware(AgentMiddleware):
    """Merge newly written research outputs into ``values.artifacts``."""

    async def aafter_model(self, state: Any, runtime: Any) -> dict[str, list[str]] | None:
        if not isinstance(state, dict):
            return None
        context = getattr(runtime, "context", None)
        if not isinstance(context, dict):
            return None
        thread_id = context.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            return None
        user_id = context.get("user_id")
        directory = await asyncio.to_thread(
            _outputs_dir, thread_id, user_id if isinstance(user_id, str) else None
        )
        present = await asyncio.to_thread(_deliverable_paths, directory)
        if not present:
            return None
        existing = state.get("artifacts") or []
        new_paths = [path for path in present if path not in existing]
        return {"artifacts": new_paths} if new_paths else None


class ArtifactsAutoPresentContributor:
    def __init__(self, middleware: ArtifactsAutoPresentMiddleware | None = None) -> None:
        self._middleware = middleware or ArtifactsAutoPresentMiddleware()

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
