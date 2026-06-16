"""FastAPI app for the Stalley Log Viewer.

Read-only backend over `agent/runs/`: lists runs, assembles per-run manifests from the structured
sidecars, streams per-step video clips with HTTP Range, and serves screenshots. No log parsing.

Run it (from the repo root):
    uv run uvicorn viewer.backend.app:app --reload --port 8000
"""

import os
import re
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse

from .fixture_capture import CaptureError, capture_fixture
from .replay_capture import CaptureError as ReplayCaptureError, capture_replay
from .fixtures import FixtureParser
from .parser import IMAGES_DIR, VIDEO_DIR, RunParser
from .pricing import load_pricing

# RUNS_ROOT defaults to <repo>/agent/runs; override via env var for tests.
# viewer/backend/app.py -> parents: [0]=backend, [1]=viewer, [2]=repo root.
_REPO_ROOT = Path(__file__).resolve().parents[2]
RUNS_ROOT = os.environ.get("STARDOJO_RUNS_ROOT") or str(_REPO_ROOT / "agent" / "runs")
FIXTURES_ROOT = os.environ.get("STARDOJO_FIXTURES_ROOT") or str(_REPO_ROOT / "fixtures")
REPLAYS_ROOT = os.environ.get("STARDOJO_REPLAYS_ROOT") or str(_REPO_ROOT / "replays")

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK = 256 * 1024

app = FastAPI(title="Stalley Log Viewer")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

pricing = load_pricing()
parser = RunParser(RUNS_ROOT, pricing)
fixtures = FixtureParser(FIXTURES_ROOT, pricing)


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


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str):
    if not parser.delete_run(run_id):
        raise HTTPException(404, "run not found")
    return {"deleted": run_id}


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


# --------------------------------------------------------------------------- fixtures


@app.post("/api/fixtures")
def create_fixture(body: dict = Body(...)):
    """Capture a fixture from a run + step (the one mutating route). Body:
    `{ run_id, step_num, name?, full_obs? }`."""
    run_id, step_num = body.get("run_id"), body.get("step_num")
    if not run_id or step_num is None:
        raise HTTPException(400, "run_id and step_num are required")
    try:
        summary = capture_fixture(
            runs_root=RUNS_ROOT,
            fixtures_root=FIXTURES_ROOT,
            run_id=run_id,
            step_num=int(step_num),
            name=body.get("name"),
            full_obs=bool(body.get("full_obs", False)),
        )
    except CaptureError as e:
        raise HTTPException(409, str(e))
    return summary


@app.post("/api/replays")
def create_replay(body: dict = Body(...)):
    """Capture a reusable step output (program + actions) from a run + step.
    Body: `{ run_id, step_num, name? }`."""
    run_id, step_num = body.get("run_id"), body.get("step_num")
    if not run_id or step_num is None:
        raise HTTPException(400, "run_id and step_num are required")
    try:
        return capture_replay(
            runs_root=RUNS_ROOT,
            replays_root=REPLAYS_ROOT,
            run_id=run_id,
            step_num=int(step_num),
            name=body.get("name"),
        )
    except ReplayCaptureError as e:
        raise HTTPException(409, str(e))


@app.get("/api/fixtures")
def list_fixtures():
    return fixtures.list_fixtures()


@app.get("/api/fixtures/{fixture_id}")
def get_fixture(fixture_id: str):
    detail = fixtures.get_fixture(fixture_id)
    if detail is None:
        raise HTTPException(404, "fixture not found")
    return detail


@app.get("/api/fixtures/{fixture_id}/trials")
def list_trials(fixture_id: str):
    if not fixtures.is_fixture(fixture_id):
        raise HTTPException(404, "fixture not found")
    return fixtures.list_trials(fixture_id)


@app.get("/api/fixtures/{fixture_id}/trials/{trial_id}")
def get_trial(fixture_id: str, trial_id: str):
    trial = fixtures.get_trial(fixture_id, trial_id)
    if trial is None:
        raise HTTPException(404, "trial not found")
    return trial


@app.get("/api/fixtures/{fixture_id}/images/{name}")
def get_fixture_image(fixture_id: str, name: str):
    if not fixtures.is_fixture(fixture_id):
        raise HTTPException(404, "fixture not found")
    path = _safe_file(os.path.join(fixtures.fixture_dir(fixture_id), IMAGES_DIR), name)
    if not path:
        raise HTTPException(404, "image not found")
    return FileResponse(path, media_type="image/jpeg")
