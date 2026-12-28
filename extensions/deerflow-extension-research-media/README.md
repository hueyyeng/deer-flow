# Research media extension

Adds two model tools in the `web` tool group for deep research:

- **`research_image`** — Tavily image search (`include_images=True`), public-URL
  and resolved-IP screening, bounded download, Pillow resize to <=1600 px, save
  into the thread's sandbox workspace at `/mnt/user-data/workspace/`. Returns
  source URLs and `saved_path` values for `view_image`, so the model visually
  verifies and describes each figure before embedding `![caption](image_url)`
  with attribution.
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
