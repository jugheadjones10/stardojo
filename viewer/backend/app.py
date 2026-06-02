"""FastAPI app for the Stalley Log Viewer.

Read-only backend over `agent/runs/`: lists runs, assembles per-run manifests from the structured
sidecars, streams per-step video clips with HTTP Range, and serves screenshots. No log parsing.

Run it (from the repo root):
    uv run uvicorn viewer.backend.app:app --reload --port 8000
"""

import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

from .parser import IMAGES_DIR, VIDEO_DIR, RunParser
from .pricing import load_pricing

# RUNS_ROOT defaults to <repo>/agent/runs; override via env var for tests.
# viewer/backend/app.py -> parents: [0]=backend, [1]=viewer, [2]=repo root.
_REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_ROOT = os.environ.get("STARDOJO_RUNS_ROOT") or str(_REPO_ROOT / "agent" / "runs")

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK = 256 * 1024

app = FastAPI(title="Stalley Log Viewer")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

parser = RunParser(RUNS_ROOT, load_pricing())


def _safe_file(base_dir: str, name: str):
    """Resolve `name` strictly inside `base_dir` (reject traversal). Returns a path or None."""
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    base = os.path.abspath(base_dir)
    path = os.path.abspath(os.path.join(base, name))
    if os.path.commonpath([base, path]) != base or not os.path.isfile(path):
        return None
    return path


def _range_response(path: str, request: Request, media_type: str):
    """Serve a file, honoring a `Range` header with a 206 Partial Content (required for <video>
    seeking). No Range header -> full 200 with Accept-Ranges advertised."""
    file_size = os.path.getsize(path)
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(path, media_type=media_type, headers={"Accept-Ranges": "bytes"})

    m = _RANGE_RE.fullmatch(range_header.strip())
    if not m:
        raise HTTPException(416, "Invalid Range header")
    start_s, end_s = m.group(1), m.group(2)
    if start_s == "":  # suffix range: bytes=-N (last N bytes)
        if end_s == "":
            raise HTTPException(416, "Invalid Range header")
        length = int(end_s)
        start, end = max(0, file_size - length), file_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else file_size - 1
    end = min(end, file_size - 1)
    if start > end or start >= file_size:
        raise HTTPException(416, headers={"Content-Range": f"bytes */{file_size}"})

    length = end - start + 1

    def stream():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                data = f.read(min(_CHUNK, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
    }
    return StreamingResponse(stream(), status_code=206, media_type=media_type, headers=headers)


@app.get("/api/runs")
def list_runs():
    return parser.list_runs()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    manifest = parser.get_manifest(run_id)
    if manifest is None:
        raise HTTPException(404, "run not found or has no planning.jsonl")
    return manifest


@app.get("/api/runs/{run_id}/video/{clip}")
def get_video(run_id: str, clip: str, request: Request):
    if not parser.is_run(run_id):
        raise HTTPException(404, "run not found")
    path = _safe_file(os.path.join(parser.run_dir(run_id), VIDEO_DIR), clip)
    if not path:
        raise HTTPException(404, "clip not found")
    return _range_response(path, request, "video/mp4")


@app.get("/api/runs/{run_id}/images/{name}")
def get_image(run_id: str, name: str):
    if not parser.is_run(run_id):
        raise HTTPException(404, "run not found")
    path = _safe_file(os.path.join(parser.run_dir(run_id), IMAGES_DIR), name)
    if not path:
        raise HTTPException(404, "image not found")
    return FileResponse(path, media_type="image/jpeg")
