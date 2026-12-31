"""Tests for the research-media extension tools."""

from __future__ import annotations

import asyncio
import io
import json
from unittest.mock import MagicMock

import httpx
from deerflow_extension_api import ExtensionPrincipal, ExtensionRegistry, ToolContext

from deerflow_extension_research_media import install
from deerflow_extension_research_media import tools

CTX = ToolContext(principal=ExtensionPrincipal(user_id="u1"), settings={}, thread_id="thread-1")


def _png_bytes(width: int = 40, height: int = 30) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (120, 40, 90)).save(buffer, format="PNG")
    return buffer.getvalue()


def _patch_fetch(monkeypatch, responses: dict[str, tuple[bytes, str]]):
    """Patch httpx.AsyncClient to serve canned URL -> (bytes, content_type)."""
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url in responses:
                body, content_type = responses[url]
                return httpx.Response(200, content=body, headers={"content-type": content_type})
            return httpx.Response(404)

        return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("deerflow_extension_research_media.tools.httpx.AsyncClient", factory)


def test_normalize_image_downscales_and_rejects_garbage():
    raw = _png_bytes(2400, 1200)
    data, ext, width, height = tools._normalize_image(raw)
    assert ext == "png"
    assert (width, height) == (1600, 800)
    assert data.startswith(b"\x89PNG")
    assert tools._normalize_image(b"not an image") is None
    # Tiny site icons and spacers are skipped; 64px is the evidence floor.
    assert tools._normalize_image(_png_bytes(48, 48)) is None
    assert tools._normalize_image(_png_bytes(64, 64)) is not None


def test_tavily_image_candidates_reads_article_images_and_dedupes():
    response = {
        "images": [
            "https://top.example/cover.png",
            "https://blog.example/a.png",
            {"url": "https://top.example/only.png", "description": "Only top"},
        ],
        "results": [
            {
                "url": "https://blog.example/post",
                "title": "PS1 post",
                "images": [
                    {"url": "https://blog.example/a.png", "description": "Diagrams"},
                    "https://blog.example/b.png",
                ],
            },
            {
                "url": "https://blog.example/mirror",
                "title": "Mirror",
                "images": [
                    "https://blog.example/a.png",
                    "https://blog.example/c.png",
                ],
            },
        ],
    }

    candidates = tools._tavily_image_candidates(response)
    assert [c.image_url for c in candidates] == [
        "https://blog.example/a.png",
        "https://blog.example/b.png",
        "https://blog.example/c.png",
        "https://top.example/cover.png",
        "https://top.example/only.png",
    ]
    first = candidates[0]
    assert first.source_url == "https://blog.example/post"
    assert first.title == "PS1 post"
    assert first.description == "Diagrams"
    assert candidates[4].description == "Only top"


def test_research_image_archives_all_article_images_and_manifest(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(tools, "_public_ip", lambda url: "public.example")
    monkeypatch.setattr(tools, "_outputs_dir", lambda thread_id, user_id: tmp_path)
    article_urls = [f"https://blog.example/img-{i}.png" for i in range(6)]
    top_url = "https://top.example/cover.png"
    responses = {
        url: (_png_bytes(120, 90), "image/png") for url in [*article_urls, top_url]
    }
    _patch_fetch(monkeypatch, responses)

    class FakeTavily:
        def __init__(self, api_key):
            pass

        async def search(self, **kwargs):
            assert kwargs["include_images"] is True
            assert kwargs["include_image_descriptions"] is True
            return {
                "images": [top_url],
                "results": [
                    {
                        "url": "https://blog.example/post",
                        "title": "PS1 post",
                        "images": [
                            {"url": url, "description": f"Figure {i}"}
                            for i, url in enumerate(article_urls)
                        ],
                    }
                ],
            }

    monkeypatch.setattr(tools, "AsyncTavilyClient", FakeTavily)

    result = asyncio.run(tools.research_image({"query": "PS1 blog"}, CTX))
    payload = result
    assert payload["total_candidates"] == 7
    assert payload["max_images"] == tools.DEFAULT_MAX_IMAGES
    assert len(payload["figures"]) == 7
    assert payload["figures"][0]["source_url"] == "https://blog.example/post"
    assert payload["figures"][0]["title"] == "PS1 post"
    assert payload["figures"][0]["description"] == "Figure 0"
    assert payload["figures"][-1]["image_url"] == top_url
    manifest_path = payload["manifest_path"]
    assert manifest_path == f"{tools.VIRTUAL_OUTPUTS}/{tools.CANDIDATES_MANIFEST_NAME}"
    manifest = json.loads((tmp_path / tools.CANDIDATES_MANIFEST_NAME).read_text())
    assert manifest["version"] == 1
    assert len(manifest["images"]) == 7
    assert manifest["images"][0]["saved_path"] == payload["figures"][0]["saved_path"]
    table = payload["markdown_attachments"]
    assert table.startswith("| Preview | File | Source |")
    for figure in payload["figures"]:
        assert figure["saved_path"] in table
    assert len([line for line in table.splitlines() if line.startswith("| ![")]) == 7
    for figure in payload["figures"]:
        assert (tmp_path / figure["saved_path"].rsplit("/", 1)[-1]).exists()


def test_research_image_defaults_to_20_and_caps_at_50(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_outputs_dir", lambda thread_id, user_id: tmp_path)

    async def fake_download(candidate):
        return candidate, candidate.image_url, b"img", "png", 100, 80

    monkeypatch.setattr(tools, "_download_image_candidate", fake_download)

    class FakeTavily:
        def __init__(self, api_key):
            pass

        async def search(self, **kwargs):
            return {
                "results": [
                    {
                        "url": "https://blog.example/one",
                        "images": [
                            f"https://blog.example/one-{i}.png" for i in range(45)
                        ],
                    },
                    {
                        "url": "https://blog.example/two",
                        "images": [
                            f"https://blog.example/two-{i}.png" for i in range(25)
                        ],
                    },
                ]
            }

    monkeypatch.setattr(tools, "AsyncTavilyClient", FakeTavily)

    default_result = asyncio.run(tools.research_image({"query": "PS1"}, CTX))
    assert default_result["total_candidates"] == 55
    assert default_result["max_images"] == 20
    assert len(default_result["figures"]) == 20

    capped_result = asyncio.run(
        tools.research_image({"query": "PS1", "max_images": 500}, CTX)
    )
    assert capped_result["total_candidates"] == 55
    assert capped_result["max_images"] == tools.MAX_ALLOWED_IMAGES
    assert len(capped_result["figures"]) == tools.MAX_ALLOWED_IMAGES
    manifest = json.loads(
        (tmp_path / tools.CANDIDATES_MANIFEST_NAME).read_text()
    )
    assert len(manifest["images"]) == tools.MAX_ALLOWED_IMAGES


def test_safe_url_rejects_private_hosts(monkeypatch):
    real_public_ip = tools._public_ip

    def public_only(url: str) -> str | None:
        if "127.0.0.1" in url or "localhost" in url or "10." in url:
            return None
        return real_public_ip(url) or "public.example"

    monkeypatch.setattr(tools, "_public_ip", public_only)
    assert tools._safe_url("https://example.com/a.png") == "https://example.com/a.png"
    assert tools._safe_url("http://127.0.0.1/admin") == ""
    assert tools._safe_url("http://10.0.0.1/secret") == ""


def test_research_image_downloads_and_returns_view_image_path(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_public_ip", lambda url: "public.example")
    monkeypatch.setattr(tools, "_outputs_dir", lambda thread_id, user_id: tmp_path)
    img_url = "https://cdn.example/chart.png"
    _patch_fetch(monkeypatch, {img_url: (_png_bytes(2000, 1000), "image/png")})

    class FakeTavily:
        def __init__(self, api_key):
            pass

        async def search(self, **kwargs):
            assert kwargs["include_images"] is True
            return {"images": [img_url, "https://cdn.example/skip.txt"]}

    monkeypatch.setattr(tools, "AsyncTavilyClient", FakeTavily)

    result = asyncio.run(tools.research_image({"query": "GPU chart", "max_images": 2}, CTX))
    payload = result
    assert len(payload["figures"]) == 1
    figure = payload["figures"][0]
    assert figure["image_url"] == img_url
    assert figure["saved_path"].startswith(tools.VIRTUAL_OUTPUTS + "/research_fig_")
    assert figure["width"] == 1600
    assert "view_image" in payload["next_steps"]
    assert (tmp_path / figure["saved_path"].rsplit("/", 1)[-1]).exists()


def test_outputs_dir_uses_user_scope(monkeypatch, tmp_path):
    from deerflow.config.paths import get_paths

    monkeypatch.setattr(get_paths(), "ensure_thread_dirs", lambda *a, **k: None)
    result = tools._outputs_dir("thread-1", "user-42")
    assert "/users/user-42/threads/thread-1/" in str(result)


def test_research_pdf_downloads_and_extracts_text(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_public_ip", lambda url: "public.example")
    pdf_url = "https://arxiv.org/pdf/1706.03762"
    _patch_fetch(monkeypatch, {pdf_url: (b"%PDF-1.4\nfake body\n", "application/pdf")})
    monkeypatch.setattr(tools, "_extract_pdf_text", lambda raw, max_chars: ("Attention Is All You Need", 15, "Attention"))

    result = asyncio.run(tools.research_pdf({"url": pdf_url}, CTX))
    payload = result
    assert payload["url"] == pdf_url
    assert payload["pages"] == 15
    assert payload["text_preview"] == "Attention Is All You Need"
    assert payload["saved_pdf"].startswith(tools.VIRTUAL_OUTPUTS + "/research_doc_")
    assert payload["saved_text"].startswith(tools.VIRTUAL_OUTPUTS + "/research_doc_")


def test_research_pdf_rejects_non_pdf(monkeypatch, tmp_path):
    monkeypatch.setattr(tools, "_public_ip", lambda url: "public.example")
    url = "https://example.com/page.html"
    _patch_fetch(monkeypatch, {url: (b"<html>nope</html>", "text/html")})

    result = asyncio.run(tools.research_pdf({"url": url}, CTX))
    assert "did not return a PDF" in result["error"]


def test_install_registers_plugin_tools(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    registry = MagicMock(spec=ExtensionRegistry)
    registry.plugin.return_value = True

    install(registry, {})

    registry.plugin.assert_called_once()
    plugin = registry.plugin.call_args.args[0]
    assert plugin.namespace == "community.research_media"
    assert [tool.name for tool in plugin.tools] == ["research_image", "research_pdf"]
    assert all(tool.group == "web" for tool in plugin.tools)
