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
from dataclasses import dataclass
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
MIN_IMAGE_EDGE = 64
MAX_REDIRECTS = 3
DEFAULT_TIMEOUT = 20.0

# Deep research evidence archive: Tavily's top-level image list is capped at
# about five, while each search result carries an `images` array extracted from
# that source article (typically 4-40 images). Archive those candidates instead
# of only the few figures the model chooses to cite. The caps remain a safety
# bound, not a relevance filter.
DEFAULT_MAX_IMAGES = 20
MAX_ALLOWED_IMAGES = 50
MAX_IMAGES_PER_SOURCE = 30
MAX_CONCURRENT_DOWNLOADS = 6
CANDIDATES_MANIFEST_NAME = "research_image_candidates.json"


@dataclass(frozen=True)
class _ImageCandidate:
    image_url: str
    source_url: str = ""
    title: str = ""
    description: str = ""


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
            if width < MIN_IMAGE_EDGE or height < MIN_IMAGE_EDGE:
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


def _image_entry(entry: object) -> tuple[str, str] | None:
    if isinstance(entry, str):
        url = entry.strip()
        return (url, "") if url else None
    if isinstance(entry, dict):
        url = entry.get("url") or entry.get("image_url")
        if not isinstance(url, str) or not url.strip():
            return None
        desc = entry.get("description") or entry.get("title") or entry.get("alt") or ""
        return url.strip(), str(desc) if desc is not None else ""
    return None


def _tavily_image_candidates(response: object) -> list[_ImageCandidate]:
    """Collect image candidates from both article results and top-level hits.

    Tavily returns a small top-level ``images`` list plus an ``images`` array
    inside every result object containing images extracted from that source
    article. Read both so article figures are archived instead of only a
    handful of top-level picks.
    """
    if not isinstance(response, dict):
        return []

    candidates: list[_ImageCandidate] = []
    seen_urls: set[str] = set()
    results = response.get("results")
    if isinstance(results, list):
        for result in results:
            if not isinstance(result, dict):
                continue
            page_url = result.get("url") if isinstance(result.get("url"), str) else ""
            title = result.get("title") if isinstance(result.get("title"), str) else ""
            entries = result.get("images")
            if not isinstance(entries, list):
                continue
            per_source = 0
            for entry in entries:
                parsed = _image_entry(entry)
                if parsed is None:
                    continue
                image_url, description = parsed
                if image_url in seen_urls:
                    continue
                seen_urls.add(image_url)
                candidates.append(
                    _ImageCandidate(
                        image_url,
                        source_url=page_url,
                        title=title[:300],
                        description=description[:300],
                    )
                )
                per_source += 1
                if per_source >= MAX_IMAGES_PER_SOURCE:
                    break

    # The top-level list also carries query-relevant images. Add any that were
    # not already attributed to an article source (usually only ~5).
    top_images = response.get("images")
    if isinstance(top_images, list):
        for entry in top_images:
            parsed = _image_entry(entry)
            if parsed is None:
                continue
            image_url, description = parsed
            if image_url in seen_urls:
                continue
            seen_urls.add(image_url)
            candidates.append(
                _ImageCandidate(image_url, description=description[:300])
            )
    return candidates


async def _download_image_candidate(
    candidate: _ImageCandidate,
) -> tuple[_ImageCandidate, str, bytes, str, int, int] | None:
    safe = await asyncio.to_thread(_safe_url, candidate.image_url)
    if not safe:
        return None
    downloaded = await _fetch_bytes(safe, max_bytes=MAX_IMAGE_BYTES, timeout=DEFAULT_TIMEOUT)
    if downloaded is None:
        return None
    raw, final_url, content_type = downloaded
    if content_type and not content_type.startswith("image/"):
        return None
    normalized = await asyncio.to_thread(_normalize_image, raw)
    if normalized is None:
        return None
    data, ext, width, height = normalized
    return candidate, final_url, data, ext, width, height


def _merge_candidates_manifest(
    workspace: Path, query: str, figures: list[dict[str, Any]]
) -> str:
    """Merge this call's downloaded figures into the thread evidence manifest."""
    path = workspace / CANDIDATES_MANIFEST_NAME
    existing: list[Any] = []
    if path.is_file():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("images"), list):
                existing = parsed["images"]
        except (OSError, ValueError):
            existing = []

    by_url: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for entry in existing:
        if not isinstance(entry, dict) or not isinstance(entry.get("image_url"), str):
            continue
        url = entry["image_url"]
        if url in by_url:
            continue
        by_url[url] = entry
        ordered.append(entry)

    for figure in figures:
        url = figure["image_url"]
        entry = {
            "image_url": url,
            "source_url": figure.get("source_url") or "",
            "title": figure.get("title") or "",
            "description": figure.get("description") or "",
            "saved_path": figure["saved_path"],
            "width": figure.get("width"),
            "height": figure.get("height"),
            "bytes": figure.get("bytes"),
            "query": query,
        }
        if url in by_url:
            by_url[url].update(entry)
        else:
            by_url[url] = entry
            ordered.append(entry)

    payload = json.dumps(
        {"version": 1, "images": ordered}, ensure_ascii=False, indent=2
    ).encode("utf-8")
    return _save_workspace_file(workspace, CANDIDATES_MANIFEST_NAME, payload)


async def research_image(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Find and archive candidate figures for a research report."""
    query = str(args.get("query") or "").strip()
    if not query:
        return {"error": "query is required"}
    try:
        max_images = max(
            1, min(MAX_ALLOWED_IMAGES, int(args.get("max_images") or DEFAULT_MAX_IMAGES))
        )
    except (TypeError, ValueError):
        max_images = DEFAULT_MAX_IMAGES

    try:
        client = AsyncTavilyClient(api_key=args.get("_tavily_api_key") or "")
        response = await client.search(
            query=query,
            max_results=3,
            include_images=True,
            include_image_descriptions=True,
        )
    except Exception:
        logger.warning("Tavily image search failed", exc_info=True)
        response = None

    candidates = _tavily_image_candidates(response)
    workspace = await asyncio.to_thread(_outputs_dir, ctx.thread_id, ctx.principal.user_id)
    figures: list[dict[str, Any]] = []
    seen_final_urls: set[str] = set()
    for start in range(0, len(candidates), MAX_CONCURRENT_DOWNLOADS):
        if len(figures) >= max_images:
            break
        batch = candidates[start : start + MAX_CONCURRENT_DOWNLOADS]
        outcomes = await asyncio.gather(
            *(_download_image_candidate(candidate) for candidate in batch)
        )
        for outcome in outcomes:
            if outcome is None or len(figures) >= max_images:
                continue
            candidate, final_url, data, ext, width, height = outcome
            if final_url in seen_final_urls:
                continue
            seen_final_urls.add(final_url)
            digest = hashlib.sha256(final_url.encode()).hexdigest()[:12]
            filename = f"research_fig_{digest}.{ext}"
            virtual_path = await asyncio.to_thread(_save_workspace_file, workspace, filename, data)
            figures.append(
                {
                    "description": candidate.description[:300],
                    "title": candidate.title[:300],
                    "source_url": candidate.source_url,
                    "image_url": final_url,
                    "saved_path": virtual_path,
                    "width": width,
                    "height": height,
                    "bytes": len(data),
                }
            )

    if not figures:
        return {
            "error": "No downloadable public images found",
            "query": query,
            "candidates": len(candidates),
        }

    manifest_path = await asyncio.to_thread(
        _merge_candidates_manifest, workspace, query, figures
    )
    return {
        "query": query,
        "figures": figures,
        "total_candidates": len(candidates),
        "max_images": max_images,
        "manifest_path": manifest_path,
        "markdown_attachments": _render_attachment_table(workspace),
        "next_steps": (
            "Every downloaded candidate is archived under /mnt/user-data/outputs and listed in "
            "the manifest, so unused figures remain available for later inspection. Call "
            "view_image only on saved_path values you intend to cite, verify and describe what "
            "the figure actually shows, embed verified figures with ![caption](image_url) and "
            "attribute the source URL in the report. Append a final '## Image attachments' "
            "section to the saved report with the markdown_attachments table (refreshed from "
            "the manifest before writing) so every archived figure renders in the report. "
            "Before finishing, call present_files with the saved_path values you plan to cite "
            "(plus any report file you wrote) so the user can see and download them in the "
            "Artifacts panel."
        ),
    }


def _render_attachment_table(workspace: Path) -> str:
    """Render a ready-to-paste Markdown table of all archived image attachments."""
    path = workspace / CANDIDATES_MANIFEST_NAME
    if not path.is_file():
        return ""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    images = parsed.get("images") if isinstance(parsed, dict) else None
    if not isinstance(images, list):
        return ""
    rows = ["| Preview | File | Source |", "| --- | --- | --- |"]
    for entry in images:
        if not isinstance(entry, dict):
            continue
        saved = entry.get("saved_path")
        if not isinstance(saved, str) or not saved.startswith(f"{VIRTUAL_OUTPUTS}/"):
            continue
        filename = saved.rsplit("/", 1)[-1]
        caption = str(entry.get("description") or entry.get("title") or filename)
        caption = caption.replace("|", "\\|").replace("[", "(").replace("]", ")").replace("\n", " ")[:120]
        source = str(entry.get("source_url") or "").replace("|", "\\|")
        rows.append(f"| ![{caption}]({saved}) | `{filename}` | {source} |")
    return "\n".join(rows) if len(rows) > 2 else ""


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
                    "Search for and archive public images (charts, diagrams, product photos, "
                    "architecture figures) relevant to a research finding. Reads Tavily's "
                    "top-level images and every search result's article images, downloading all "
                    "safe candidates up to the requested count (default 20, max 50) and recording "
                    "a manifest of saved files and source pages. Returns saved sandbox paths, "
                    "source URLs and descriptions. Call view_image only on saved_path values you "
                    "intend to cite to visually verify and describe a figure before embedding it "
                    "as ![caption](image_url) with source attribution; unused archived candidates "
                    "remain available to inspect later."
                ),
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "minLength": 1, "maxLength": 300},
                        "max_images": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_ALLOWED_IMAGES,
                            "description": (
                                "Maximum candidate images to download and archive for this "
                                "query. Defaults to 20, max 50. Includes each result's article images."
                            ),
                        },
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
