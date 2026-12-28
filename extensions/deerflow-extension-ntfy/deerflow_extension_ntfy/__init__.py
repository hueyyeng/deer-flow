"""Operator-installed extension that sends ntfy push alerts on run completion."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import ExtensionInstall, ExtensionRegistry, extension

from deerflow_extension_ntfy.notifier import (
    NtfyCompletionMiddleware,
    NtfyMiddlewareContributor,
)

logger = logging.getLogger(__name__)

__all__ = ["install"]


@extension(api="0.2.0", name="ntfy")
def install(registry: ExtensionRegistry, config: Mapping[str, Any]) -> None:
    """Register the lead-only ntfy completion middleware."""
    if config.get("enabled", True) is False:
        return
    url = config.get("url") or os.environ.get("NTFY_URL")
    token = config.get("token") or os.environ.get("NTFY_TOKEN")
    if not url:
        logger.warning("ntfy extension: no url configured (set NTFY_URL or plugins[].config.url)")
        return
    middleware = NtfyCompletionMiddleware(
        url=str(url),
        token=str(token) if token else None,
        app_url=str(config.get("app_url") or os.environ.get("DEER_FLOW_APP_URL") or "http://localhost:2026"),
        title_prefix=str(config.get("title_prefix") or "DeerFlow"),
        preview_chars=int(config.get("preview_chars") or 400),
        progress_every_turns=max(0, int(config.get("progress_every_turns") or 0)),
    )
    registry.middlewares(NtfyMiddlewareContributor(middleware))


_entry_point: ExtensionInstall = install
