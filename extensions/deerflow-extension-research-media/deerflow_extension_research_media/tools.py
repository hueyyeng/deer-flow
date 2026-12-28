"""Research media tools: visual figures and local PDF text extraction.

Both tools write into the thread's sandbox workspace so the lead agent can
call ``view_image`` on downloaded figures and ``read_file`` on extracted PDF
text, and return citation metadata for the final report.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import logging
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from deerflow.community.url_safety import safe_public_result_url
from deerflow.config.paths import VIRTUAL_PATH_PREFIX, get_paths
from deerflow_extension_api import ModelTool, PluginContribution, ToolContext
from PIL import Image, UnidentifiedImageError
from tavily import AsyncTavilyClient

logger = logging.getLogger(__name__)

VIRTUAL_OUTPUTS = f"{VIRTUAL_PATH_PREFIX}/outputs"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_IMAGE_EDGE = 1600
MAX_REDIRECTS = 3
DEFAULT_TIMEOUT = 20.0


def _public_ip(url: str) -> str | None:
    """Reject non-public hosts before connecting (dns rebinding still bounded by host egress)."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    host = parsed.hostname
    if not host or parsed.scheme not in ("http", "https"):
        return None
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        return None
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            return None
        if not addr.is_global or addr.is_multicast or addr.is_reserved:
            return None
    return host


def _safe_url(value: object) -> str:
    url = safe_public_result_url(value)
    if not url or _public_ip(url) is None:
        return ""
    return url


async def _fetch_bytes(url: str, *, max_bytes: int, timeout: float) -> tuple[bytes, str, str] | None:
    """Fetch with bounded redirects, size and public-IP checks. Returns (bytes, final_url, content_type)."""
    current = url
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            if not await asyncio.to_thread(_safe_url, current):
                return None
            try:
                response = await client.get(current)
            except Exception:
                logger.warning("research-media download failed for %s", current[:120], exc_info=True)
                return None
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    return None
                current = urljoin(current, location)
                continue
            if response.status_code != 200:
                return None
            if int(response.headers.get("content-length") or 0) > max_bytes:
                return None
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes(8192):
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            return b"".join(chunks), str(response.url), content_type
    return None


def _outputs_dir(thread_id: str | None, user_id: str | None = None) -> Path:
    """Resolve the exact user-scoped outputs root for this caller.

    Authenticated runs mount ``/mnt/user-data/outputs`` to the user-scoped
    thread outputs directory; omitting ``user_id`` writes to the legacy
    unscoped path that ``view_image`` and ``present_files`` cannot see.
    """
    paths = get_paths()
    key = thread_id or "research-media"
    target = paths.sandbox_outputs_dir(key, user_id=user_id)
    paths.ensure_thread_dirs(key, user_id=user_id)
    return target


def _save_workspace_file(workspace: Path, name: str, data: bytes) -> str:
    destination = workspace / name
    destination.write_bytes(data)
    try:
        destination.chmod(0o666)
    except OSError:
        pass
    return f"{VIRTUAL_OUTPUTS}/{name}"


def _normalize_image(raw: bytes) -> tuple[bytes, str, int, int] | None:
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            fmt = (image.format or "").upper()
            if fmt not in ("JPEG", "PNG", "WEBP", "GIF"):
                return None
            width, height = image.size
            if width < 32 or height < 32:
                return None
            if max(width, height) > MAX_IMAGE_EDGE:
                scale = MAX_IMAGE_EDGE / max(width, height)
                image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))), Image.Resampling.LANCZOS)
                width, height = image.size
            if fmt in ("JPEG", "PNG", "WEBP"):
                out_format = fmt
                ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt]
                buffer = io.BytesIO()
                if fmt == "JPEG" and image.mode != "RGB":
                    image = image.convert("RGB")
                image.save(buffer, format=out_format, optimize=True)
                return buffer.getvalue(), ext, width, height
            return raw, "gif", width, height
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def _tavily_images(items: object) -> list[tuple[str, str]]:
    """Return (image_url, description) pairs from Tavily's images field."""
    out: list[tuple[str, str]] = []
    if not isinstance(items, list):
        return out
    for entry in items:
        if isinstance(entry, str):
            out.append((entry, ""))
        elif isinstance(entry, dict):
            url = entry.get("url") or entry.get("image_url")
            desc = entry.get("description") or entry.get("title") or ""
            if isinstance(url, str):
                out.append((url, str(desc)))
    return out


async def research_image(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Find and download candidate figures for a research report."""
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query is required"}
    try:
        max_images = max(1, min(5, int(args.get("max_images") or 3)))
    except (TypeError, ValueError):
        max_images = 3

    try:
        client = AsyncTavilyClient(api_key=args.get("_tavily_api_key") or "")
        response = await client.search(query=query, max_results=3, include_images=True)
        candidates = _tavily_images(response.get("images") if isinstance(response, dict) else None)
    except Exception:
        logger.warning("Tavily image search failed", exc_info=True)
        candidates = []

    workspace = await asyncio.to_thread(_outputs_dir, ctx.thread_id, ctx.principal.user_id)
    figures: list[dict[str, Any]] = []
    seen: set[str] = set()
    for image_url, description in candidates:
        if len(figures) >= max_images:
            break
        safe = await asyncio.to_thread(_safe_url, image_url)
        if not safe or safe in seen:
            continue
        seen.add(safe)
        downloaded = await _fetch_bytes(safe, max_bytes=MAX_IMAGE_BYTES, timeout=DEFAULT_TIMEOUT)
        if downloaded is None:
            continue
        raw, final_url, content_type = downloaded
        if content_type and not content_type.startswith("image/"):
            continue
        normalized = _normalize_image(raw)
        if normalized is None:
            continue
        data, ext, width, height = normalized
        digest = hashlib.sha256(final_url.encode()).hexdigest()[:12]
        filename = f"research_fig_{digest}.{ext}"
        virtual_path = _save_workspace_file(workspace, filename, data)
        figures.append(
            {
                "description": description[:300],
                "image_url": final_url,
                "saved_path": virtual_path,
                "width": width,
                "height": height,
                "bytes": len(data),
            }
        )

    if not figures:
        return {"error": "No downloadable public images found", "query": query}

    return {
        "query": query,
        "figures": figures,
        "next_steps": (
            "Call view_image on each saved_path to visually verify and describe the figure. "
            "Only cite/embed figures you inspected; embed with ![caption](image_url) and "
            "attribute the source URL in the report. Before finishing, call present_files "
            "with these saved_path values (plus any report file you wrote) so the user can "
            "see and download them in the Artifacts panel."
        ),
    }


def _extract_pdf_text(raw: bytes, max_chars: int) -> tuple[str, int, str]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        pages: list[str] = []
        total = 0
        for page in pdf.pages[:40]:
            text = page.extract_text() or ""
            pages.append(text)
            total += len(text)
            if total >= max_chars * 2:
                break
        return "\n\n".join(pages), len(pdf.pages), str((pdf.metadata or {}).get("Title") or "")[:300]


async def research_pdf(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Download a public PDF (arXiv paper, GDC slides, ...) and extract its text."""
    url = str(args.get("url") or "").strip()
    safe = await asyncio.to_thread(_safe_url, url)
    if not safe:
        return {"error": "URL is missing or not a public HTTP(S) URL", "url": url}
    try:
        max_chars = max(500, min(40000, int(args.get("max_chars") or 12000)))
    except (TypeError, ValueError):
        max_chars = 12000

    downloaded = await _fetch_bytes(safe, max_bytes=MAX_PDF_BYTES, timeout=30.0)
    if downloaded is None:
        return {"error": "Could not download PDF", "url": safe}
    raw, final_url, _ = downloaded
    if not raw.lstrip().startswith(b"%PDF"):
        return {"error": "URL did not return a PDF", "url": final_url}

    workspace = await asyncio.to_thread(_outputs_dir, ctx.thread_id, ctx.principal.user_id)
    digest = hashlib.sha256(final_url.encode()).hexdigest()[:12]
    pdf_path = await asyncio.to_thread(_save_workspace_file, workspace, f"research_doc_{digest}.pdf", raw)

    try:
        full_text, page_count, title = await asyncio.to_thread(_extract_pdf_text, raw, max_chars)
    except Exception:
        logger.warning("PDF text extraction failed for %s", final_url[:120], exc_info=True)
        return {"error": "PDF downloaded but text extraction failed", "url": final_url, "saved_pdf": pdf_path}

    text_path = await asyncio.to_thread(
        _save_workspace_file, workspace, f"research_doc_{digest}.txt", full_text.encode("utf-8")
    )
    return {
        "url": final_url,
        "title": str(title)[:300],
        "pages": page_count,
        "saved_pdf": pdf_path,
        "saved_text": text_path,
        "text_preview": full_text[:max_chars],
        "truncated": len(full_text) > max_chars,
    }


def build_plugin(*, tavily_api_key: str = "") -> PluginContribution:
    """Bind the env API key into the tool handlers without exposing it in args."""

    async def image_handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        return await research_image({**args, "_tavily_api_key": tavily_api_key}, ctx)

    return PluginContribution(
        namespace="community.research_media",
        title="Research Media",
        description="Download visual figures and extract text from research PDFs.",
        enabled=True,
        tools=(
            ModelTool(
                "research_image",
                (
                    "Search for and download public images (charts, diagrams, product photos, "
                    "architecture figures) relevant to a research finding. Returns saved sandbox "
                    "paths and source URLs. Always call view_image on saved_path to visually "
                    "verify and describe a figure before embedding it as ![caption](image_url) "
                    "with source attribution."
                ),
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 300},
                        "max_images": {"type": "integer", "minimum": 1, "maximum": 5},
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                image_handler,
                group="web",
            ),
            ModelTool(
                "research_pdf",
                (
                    "Download and extract readable text from a public PDF (arXiv paper, "
                    "conference/GDC slides, technical report). Returns the sandbox text path "
                    "and a text preview for citation. Use when a research source is a PDF "
                    "and web_fetch cannot read it."
                ),
                {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "minLength": 8, "maxLength": 1000},
                        "max_chars": {"type": "integer", "minimum": 500, "maximum": 40000},
                    },
                    "required": ["url"],
                    "additionalProperties": False,
                },
                research_pdf,
                group="web",
            ),
        ),
    )
