"""Tests for automatic artifacts registration."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

from deerflow_extension_api import AgentBuildContext, AgentScope, ExtensionRegistry

from deerflow_extension_research_media import install
from deerflow_extension_research_media.auto_present import (
    ArtifactsAutoPresentContributor,
    ArtifactsAutoPresentMiddleware,
)


class _Runtime:
    def __init__(self, context: dict) -> None:
        self.context = context


def test_auto_present_returns_only_new_deliverables(monkeypatch, tmp_path):
    (tmp_path / "research_fig_aaa.png").write_bytes(b"png")
    (tmp_path / "ps1_report.md").write_text("# report")
    (tmp_path / "research_doc_bbb.pdf").write_bytes(b"%PDF")
    (tmp_path / "web_search-123.txt").write_text("internal")
    (tmp_path / "research_image_candidates.json").write_text("{\"images\":[]}")
    (tmp_path / ".hidden.png").write_bytes(b"hidden")
    monkeypatch.setattr(
        "deerflow_extension_research_media.auto_present._outputs_dir",
        lambda thread_id, user_id: tmp_path,
    )
    middleware = ArtifactsAutoPresentMiddleware()
    runtime = _Runtime({"thread_id": "t-1", "user_id": "u-1"})

    result = asyncio.run(
        middleware.aafter_model(
            {"artifacts": ["/mnt/user-data/outputs/research_fig_aaa.png"]}, runtime
        )
    )

    assert result == {
        "artifacts": [
            "/mnt/user-data/outputs/ps1_report.md",
            "/mnt/user-data/outputs/research_doc_bbb.pdf",
        ]
    }
    all_paths = ["/mnt/user-data/outputs/research_fig_aaa.png", *result["artifacts"]]
    assert asyncio.run(middleware.aafter_model({"artifacts": all_paths}, runtime)) is None


def test_install_registers_lead_only_auto_present_middleware(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    registry = MagicMock(spec=ExtensionRegistry)
    registry.plugin.return_value = True

    install(registry, {})

    contributors = [c for c in registry.middlewares.call_args_list]
    assert len(contributors) == 1
    contributor = contributors[0].args[0]
    assert isinstance(contributor, ArtifactsAutoPresentContributor)
    lead = contributor.contribute_middlewares({}, AgentBuildContext(scope=AgentScope.LEAD))
    subagent = contributor.contribute_middlewares({}, AgentBuildContext(scope=AgentScope.SUBAGENT))
    assert len(lead) == 1
    assert isinstance(lead[0].middleware, ArtifactsAutoPresentMiddleware)
    assert subagent == ()
