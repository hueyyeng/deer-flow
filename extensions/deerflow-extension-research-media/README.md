# Research media extension

Adds two model tools in the `web` tool group for deep research:

- **`research_image`** — Tavily image search (`include_images=True`,
  `include_image_descriptions=True`). It reads both Tavily's small top-level
  image list and **every search result's `images` array** (the images extracted
  from each article), then screens public/resolved-IP URLs, downloads with
  bounded concurrency, resizes to <=1600 px, and saves every safe candidate into
  the thread's outputs as `research_fig_<hash>.<ext>` (min edge 64 px to skip
  site icons). Defaults to archiving **20 candidates per call (max 50, max 30
  per source article)**; results include source page URL, title, description,
  and `saved_path` for `view_image`. Every downloaded candidate is also merged
  into `/mnt/user-data/outputs/research_image_candidates.json`, so unused
  evidence stays inspectable and can be cleaned up later. The model still
  `view_image`s and cites only the figures it verifies in the report.
- **`research_pdf`** — bounded PDF download (arXiv papers, GDC/conference
  slides), `pdfplumber` text extraction, save `.pdf` and `.txt` into the
  sandbox workspace, return a text preview for citation. Bypasses Jina Reader
  domain blocks on arXiv.

## Setup

```yaml
plugins:
  - use: deerflow_extension_research_media:install
    name: research-media
```

`TAVILY_API_KEY` is read from the Gateway environment. The tools are registered
in group `web`; no additional `tool_groups` entry is needed.

Downloaded files are written per thread under `DEER_FLOW_HOME/threads/<id>/user-data/workspace/`.
