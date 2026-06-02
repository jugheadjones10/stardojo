# Step 1c — Capture per-step token usage and cost

> Part of the Stalley Log Viewer build. Third backend-instrumentation step (after 1a's
> per-run directory and 1b's per-step video). Still no viewer code — we just stop throwing
> away data the LLM providers already hand back, and write it next to the run's other
> artifacts.

## Objective

The viewer needs to show, per step and per run: how many tokens the call used, how much of
the model's context window that filled, and what it cost. The providers **already return**
all the token counts on every call — the agent just discards them. We will persist them to a
`usage.jsonl` file in the run directory, one line per step:

```
agent/runs/<run_id>/
  logs/stardojo.log
  video_splits/*.mp4
  steps.jsonl          # from 1b
  usage.jsonl          # <- this step
```

Each line is a self-contained JSON record so the backend can read it incrementally (and a
live run can be read mid-flight).

---

## Background: the `info` that gets thrown away

Every provider's `create_completion` returns a **tuple** `(response_text, info)`. In
[`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py),
`run_planning` keeps the text and drops `info` on the floor:

```128:134:agent/stardojo/stardojo_stalley_agent.py
        message_prompts = self.llm_provider.assemble_prompt(template_str=self.template, params=template_params)
        logger.debug(f'{logger.UPSTREAM_MASK}{json.dumps(message_prompts, ensure_ascii=False)}\n')

        # Call the LLM provider for decision making
        response, info = self.llm_provider.create_completion(message_prompts)

        logger.debug(f'{logger.DOWNSTREAM_MASK}{response}\n')
```

`run_planning` is the right place to log usage: it runs **once per step**, and it receives
`step_num` as an argument, so we don't have to thread step numbers anywhere new.

### What's in `info` (it depends on the provider)

The shape is *almost* the same across providers, with one wrinkle. OpenRouter
([`openrouter.py`](../../agent/stardojo/provider/llm/openrouter.py) `_response_info`) returns:

```123:131:agent/stardojo/provider/llm/openrouter.py
    def _response_info(self, response: Any, model: str) -> Dict[str, Any]:
        usage = getattr(response, "usage", None)
        return {
            "prompt_tokens": getattr(usage, "prompt_tokens", 0),
            "completion_tokens": getattr(usage, "completion_tokens", 0),
            "total_tokens": getattr(usage, "total_tokens", 0),
            "system_fingerprint": getattr(response, "system_fingerprint", None),
            "model": getattr(response, "model", model),
        }
```

The base OpenAI provider returns the same token fields **but no `model` key**:

```365:370:agent/stardojo/provider/llm/openai.py
            info = {
                "prompt_tokens" : response.usage.prompt_tokens,
                "completion_tokens" : response.usage.completion_tokens,
                "total_tokens" : response.usage.total_tokens,
                "system_fingerprint" : response.system_fingerprint,
            }
```

Two consequences for our logger:

1. **Don't rely on `info["model"]`.** Read it if present, else fall back to the provider's
   configured model (`self.llm_provider.llm_model`).
2. **There is no cost field yet.** OpenAI/Claude-direct never return a price; the backend will
   compute cost from a pricing table later. OpenRouter *can* return a native cost — we wire
   that in as an optional enhancement (Edit 2) and store it when present.

Each step builds a **fresh** prompt (no accumulated chat history), so a step's
`prompt_tokens` *is* its context-window usage — no bookkeeping across steps needed.

---

## Edit 1 — append a usage record per step

File: [`agent/stardojo/stardojo_stalley_agent.py`](../../agent/stardojo/stardojo_stalley_agent.py)

Add a `time` import at the top (the file already imports `json` and `os`):

```python
import time
```

Then, right after the `create_completion` call in `run_planning`, append one line to
`usage.jsonl`:

```python
        # Call the LLM provider for decision making
        response, info = self.llm_provider.create_completion(message_prompts)

        self._log_usage(step_num, info)

        logger.debug(f'{logger.DOWNSTREAM_MASK}{response}\n')
```

And add the helper (anywhere in `StalleyAgent`, e.g. next to `_normalize_program`):

```python
    def _log_usage(self, step_num, info):
        """Append one token/cost record per step to runs/<run_id>/usage.jsonl.

        Best-effort: usage logging must never crash a run, so failures are swallowed.
        """
        info = info or {}
        record = {
            "step_num": step_num,
            "ts": time.time(),
            "model": info.get("model") or getattr(self.llm_provider, "llm_model", None),
            "prompt_tokens": info.get("prompt_tokens", 0),
            "completion_tokens": info.get("completion_tokens", 0),
            "total_tokens": info.get("total_tokens", 0),
            "cost": info.get("cost"),  # native cost if the provider gave one, else None
            "system_fingerprint": info.get("system_fingerprint"),
        }
        try:
            path = os.path.join(config.work_dir, "usage.jsonl")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                f.flush()
        except Exception as e:
            logger.warn(f"usage logging failed for step {step_num}: {e}")
```

Why this shape:

- **`config.work_dir`** already points at the per-run folder (1a), so the file lands beside
  `steps.jsonl`/`logs/` automatically.
- **Append + `flush()` per line** mirrors `steps.jsonl` (1b): a live run is readable
  mid-flight, and a crash still leaves every completed step's usage on disk.
- **`ts` is an epoch float**, matching the `step_exec_start/end` epochs in `steps.jsonl`, so
  the backend can line usage up with clips/steps without timezone guesswork.
- **`cost` is `None`** unless the provider supplied one (Edit 2). The backend treats `null`
  cost as "compute from the pricing table".

---

## Edit 2 (optional) — capture OpenRouter's native cost

OpenRouter can return the actual credits a call cost if you opt in with usage accounting.
This avoids maintaining a price table for OpenRouter models.

File: [`agent/stardojo/provider/llm/openrouter.py`](../../agent/stardojo/provider/llm/openrouter.py)

**(a)** Ask for usage accounting in the request kwargs (`_completion_kwargs`):

```python
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "seed": seed,
            "max_completion_tokens": max_tokens,
            "stream": False,
            # Ask OpenRouter to attach the native cost to response.usage.
            # Source: https://openrouter.ai/docs/use-cases/usage-accounting
            "extra_body": {"usage": {"include": True}},
        }
```

**(b)** Read it back in `_response_info` (guard it — the field is absent unless requested, and
non-OpenRouter-compatible paths won't have it):

```python
    def _response_info(self, response: Any, model: str) -> Dict[str, Any]:
        usage = getattr(response, "usage", None)
        return {
            "prompt_tokens": getattr(usage, "prompt_tokens", 0),
            "completion_tokens": getattr(usage, "completion_tokens", 0),
            "total_tokens": getattr(usage, "total_tokens", 0),
            "cost": getattr(usage, "cost", None),  # USD credits, only if usage accounting on
            "system_fingerprint": getattr(response, "system_fingerprint", None),
            "model": getattr(response, "model", model),
        }
```

> Confirm the exact field at runtime — depending on SDK/version the cost may live at
> `usage.cost` or under `usage.cost_details`. If you can't get it inline, OpenRouter also
> exposes `GET /generation?id=<id>` to fetch cost after the fact. Either way, keep the
> `getattr(..., None)` guard so OpenAI/Claude (which never set it) just record `cost = None`.

OpenAI/Claude-direct intentionally stay cost-free here; the backend computes their cost from
`model_pricing.json` using `prompt_tokens`/`completion_tokens`.

---

## Verify it works

Run a short task, then inspect the new file in the run directory:

```bash
RUN=$(ls -td agent/runs/*/ | head -1)
cat "$RUN"usage.jsonl
```

Expect one JSON line per step, e.g.:

```json
{"step_num": 0, "ts": 1733040000.12, "model": "openai/gpt-4o-mini", "prompt_tokens": 5123, "completion_tokens": 187, "total_tokens": 5310, "cost": 0.00091, "system_fingerprint": null}
```

Checks:

- **Line count == number of steps** the run executed.
- **`prompt_tokens` is non-zero** and grows/shrinks with how much you put in the prompt
  (screenshots dominate).
- **`model`** matches your active config's `comp_model`.
- **`cost`** is a number if you did Edit 2 with OpenRouter; otherwise `null` (expected — the
  backend fills it in from the pricing table).

To confirm it's readable **mid-run** (needed for live mode in a later step), tail it while a
run is going:

```bash
tail -f "$RUN"usage.jsonl
```

A new line should appear as each step's LLM call returns, before the run finishes.

---

## Gotchas & notes

- **`info` shape is provider-dependent.** Only OpenRouter includes `model`; always fall back
  to `self.llm_provider.llm_model`. All providers include the three token counts.
- **One line per step, not per LLM call edge cases.** `run_planning` makes exactly one
  `create_completion` call per step, and provider-level retries (`backoff`) re-issue the same
  call and return once — so you get exactly one record per completed step. If you ever add
  extra LLM calls inside a step (e.g. self-reflection), log each separately or aggregate.
- **Cost may be `None`.** That's not an error — it's the signal for the backend to price the
  step from `model_pricing.json`. Don't default it to `0`, or real cost will read as free.
- **Logging is best-effort.** The `try/except` ensures a disk hiccup or a missing `work_dir`
  never takes down a run; you just lose that line and get a warning.
- **Context-window % is derived later.** We store raw `prompt_tokens`; the backend divides by
  the model's `context_window` (from `model_pricing.json`) to show the usage bar. Nothing to
  compute here.

---

## Done when

- [ ] `run_planning` calls `self._log_usage(step_num, info)` instead of discarding `info`
      (Edit 1).
- [ ] `_log_usage` appends a flushed JSON line per step to `runs/<run_id>/usage.jsonl` with
      `step_num`, `ts`, `model`, token counts, and `cost`.
- [ ] (Optional) OpenRouter requests usage accounting and `_response_info` surfaces
      `usage.cost`; OpenAI/Claude still record `cost = null` (Edit 2).
- [ ] A real run produces a `usage.jsonl` with one line per step, readable while the run is
      still in progress.

Next step: **1d — write a `status.json` run marker** so the backend can tell live runs from
finished ones, then on to the FastAPI backend.
