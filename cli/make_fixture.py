#!/usr/bin/env python3
"""Capture a fixture from a run + step.

A thin CLI wrapper over ``viewer.backend.fixture_capture.capture_fixture`` (the same code the
``POST /api/fixtures`` endpoint calls), so the on-disk fixture is identical either way.

Examples:
    uv run python cli/make_fixture.py --run 20260605_155957_farming_clear_all_debris_in_farm --step 0
    uv run python cli/make_fixture.py --run <run_id> --step 0 --name "Clear all debris — initial state"
"""
import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from viewer.backend.fixture_capture import CaptureError, capture_fixture  # noqa: E402

DEFAULT_RUNS_ROOT = _REPO_ROOT / "agent" / "runs"
DEFAULT_FIXTURES_ROOT = _REPO_ROOT / "fixtures"


def main() -> int:
    ap = argparse.ArgumentParser(description="Capture a fixture from a run + step.")
    ap.add_argument("--run", required=True, help="run id under agent/runs/")
    ap.add_argument("--step", type=int, required=True, help="step number to freeze")
    ap.add_argument("--name", default=None, help="human-readable fixture name")
    ap.add_argument("--full-obs", action="store_true", help="(reserved) keep the full observation")
    ap.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    ap.add_argument("--fixtures-root", default=str(DEFAULT_FIXTURES_ROOT))
    args = ap.parse_args()

    try:
        summary = capture_fixture(
            runs_root=args.runs_root,
            fixtures_root=args.fixtures_root,
            run_id=args.run,
            step_num=args.step,
            name=args.name,
            full_obs=args.full_obs,
        )
    except CaptureError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(f"captured fixture: {summary['id']}")
    print(f"  name:   {summary['name']}")
    print(f"  source: run={summary['source']['run_id']} step={summary['source']['step_num']}")
    print(f"  images: {summary['num_images']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
