"""Operator-installed extension adding visual-figure and PDF research tools."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import Any

from deerflow_extension_api import ExtensionInstall, ExtensionRegistry, extension

from deerflow_extension_research_media.auto_present import ArtifactsAutoPresentContributor
from deerflow_extension_research_media.tools import build_plugin

logger = logging.getLogger(__name__)

__all__ = ["install"]


@extension(api="0.2.0", name="research-media")
def install(registry: ExtensionRegistry, config: Mapping[str, Any]) -> None:
    """Register research_image and research_pdf model tools."""
    if config.get("enabled", True) is False:
        return
    key = config.get("tavily_api_key") or os.environ.get("TAVILY_API_KEY") or ""
    if not registry.plugin(build_plugin(tavily_api_key=key)):
        logger.warning("research-media extension: plugin registration was rejected")
    registry.middlewares(ArtifactsAutoPresentContributor())


_entry_point: ExtensionInstall = install
