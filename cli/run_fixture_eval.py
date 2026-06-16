#!/usr/bin/env python3
"""Sweep models x prompt versions against a fixture and write trials. No game involved.

Reuses the production planning core (``stardojo.planner.plan_once``) so the prompt rendering,
model call, and response parsing match a live run exactly. Each (model x prompt x repeat) is
written as ``fixtures/<fixture_id>/trials/<trial_id>.json`` (no prompt text stored; provenance is
``prompt_version`` + ``render_hash``).

Example:
    uv run python cli/run_fixture_eval.py \
        --fixture clear_all_debris_in_farm__..._step000 \
        --models google/gemini-2.5-flash openai/gpt-5-mini \
        --prompts action_planning_open \
        --repeats 2 --concurrency 4
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_AGENT_ROOT = _REPO_ROOT / "agent"
for p in (str(_REPO_ROOT), str(_AGENT_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from stardojo.planner import prompt_templates  # noqa: E402
from stardojo.planner.plan_once import plan_once  # noqa: E402
from stardojo.provider.llm.openrouter import OpenRouterProvider  # noqa: E402

DEFAULT_FIXTURES_ROOT = _REPO_ROOT / "fixtures"
OPENROUTER_CONFIG = _REPO_ROOT / "agent" / "conf" / "openrouter_config.json"


def _load_fixture(fixtures_root: Path, fixture_id: str) -> dict:
    path = fixtures_root / fixture_id / "fixture.json"
    if not path.is_file():
        raise SystemExit(f"fixture not found: {fixture_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def _abs_image_params(params: dict, fixture_dir: Path) -> dict:
    """Resolve fixture-relative image_paths to absolute paths so embedding finds the files."""
    out = dict(params)
    out["image_paths"] = [str(fixture_dir / rel) for rel in (params.get("image_paths") or [])]
    return out


def _trial_id(model: str, version: str, render_hash: str, sample: int) -> str:
    slug = model.replace("/", "-").replace(":", "-")
    short = (render_hash or "").replace("sha256:", "")[:6] or "nohash"
    suffix = f"__r{sample}" if sample else ""
    return f"{slug}__{version}__{short}{suffix}"


def _make_provider() -> OpenRouterProvider:
    cfg = json.loads(OPENROUTER_CONFIG.read_text(encoding="utf-8"))
    provider = OpenRouterProvider()
    provider.init_provider(cfg)
    return provider


async def _run_sweep(args) -> int:
    fixtures_root = Path(args.fixtures_root)
    fixture = _load_fixture(fixtures_root, args.fixture)
    fixture_dir = fixtures_root / args.fixture
    trials_dir = fixture_dir / "trials"
    trials_dir.mkdir(parents=True, exist_ok=True)

    base_params = fixture.get("context", {}).get("params", {})
    params = _abs_image_params(base_params, fixture_dir)

    provider = _make_provider()
    sem = asyncio.Semaphore(args.concurrency)

    # Pre-load templates once per version (name == template filename stem).
    templates = {v: prompt_templates.load_template(v) for v in args.prompts}

    jobs = [
        (model, version, sample)
        for model in args.models
        for version in args.prompts
        for sample in range(args.repeats)
    ]

    async def _one(model: str, version: str, sample: int):
        async with sem:
            result = await asyncio.to_thread(
                plan_once,
                params=params,
                template_str=templates[version],
                llm_provider=provider,
                model=model,
                temperature=args.temperature,
            )
        trial_id = _trial_id(model, version, result.render_hash, sample)
        trial = {
            "trial_id": trial_id,
            "fixture_id": args.fixture,
            "created_at": time.time(),
            "model": model,
            "prompt_version": version,
            "prompt_path": prompt_templates.template_relpath(version),
            "render_hash": result.render_hash,
            "params": {"temperature": args.temperature, "sample": sample},
            "raw_response": result.raw_response,
            "reasoning": result.reasoning,
            "program": result.program,
            "actions": result.actions,
            "usage": result.usage,
            "cost_usd": (result.usage or {}).get("cost"),
            "latency_ms": result.latency_ms,
            "error": result.error,
        }
        (trials_dir / f"{trial_id}.json").write_text(
            json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        status = "ERROR" if result.error else "ok"
        print(f"[{status}] {trial_id}  ({result.latency_ms} ms)")
        return trial_id

    print(f"running {len(jobs)} trial(s) against {args.fixture} (concurrency={args.concurrency})")
    await asyncio.gather(*[_one(m, v, s) for (m, v, s) in jobs])
    print(f"done -> {trials_dir}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Sweep models x prompts against a fixture.")
    ap.add_argument("--fixture", required=True, help="fixture id under fixtures/")
    ap.add_argument("--models", nargs="+", required=True, help="OpenRouter model slugs")
    ap.add_argument("--prompts", nargs="+", default=[prompt_templates.DEFAULT_TEMPLATE],
                    help=f"prompt template names (available: {prompt_templates.list_templates()})")
    ap.add_argument("--repeats", type=int, default=1, help="samples per (model, prompt)")
    ap.add_argument("--temperature", type=float, default=None)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--fixtures-root", default=str(DEFAULT_FIXTURES_ROOT))
    args = ap.parse_args()

    if os.getenv("OPENROUTER_API_KEY") is None:
        print("warning: OPENROUTER_API_KEY not set; trials will record errors.", file=sys.stderr)
    return asyncio.run(_run_sweep(args))


if __name__ == "__main__":
    raise SystemExit(main())
