# Step 3 — The Vite + React frontend

> Final part of the Stalley Log Viewer build. Parts 1–2 turned every run into a self-contained
> directory of structured sidecars and exposed them through a read-only FastAPI backend
> ([`2-fastapi-backend.md`](2-fastapi-backend.md)). This step builds the **browser UI** that
> consumes that API: a run/step sidebar, a per-step video that seeks to individual actions, full
> LLM input/output panels, and token/cost/context analytics — with **live polling** for
> in-progress runs.

## Objective

A small single-page app (Vite + React + TS + Tailwind v4 + shadcn/ui) that:

1. **Lists runs** in a collapsible left sidebar (each run expands to its steps), with a **live
   badge** on running runs.
2. **Plays the selected step's clip** filling the main area, with an **action row** below it —
   clicking an action seeks the video to that action's `[start_s, end_s]` window (loop toggle,
   active-action highlight).
3. **Shows the LLM I/O** for the step: an Input panel (prompt messages + the step's screenshots),
   an Output panel (reasoning / generated program / actions), and a collapsible JSON tree.
4. **Surfaces analytics**: per-step context-window bar + cost, a per-run totals header, and a
   per-step token/cost trend chart.
5. Stays **live**: polls `running` runs (list + open manifest) and stops once the run is
   terminal; the still-executing step shows an "in progress" placeholder (no clip yet).

> **Data fetching: SWR, not React Query.** The original plan named React Query; we use
> [SWR](https://swr.vercel.app) instead. It's a smaller API for this read-only, poll-driven app:
> `useSWR(key, fetcher)` plus a `refreshInterval` that we drive from the manifest's `live` flag.
> No mutations, no cache invalidation graph — just keyed reads that auto-revalidate.

---

## Prerequisite: the backend contract

The backend from Part 2 is the only data source. Recap of the two JSON shapes the UI binds to
(see [`2-fastapi-backend.md`](2-fastapi-backend.md) for the authoritative schema):

`GET /api/runs` → run summaries for the sidebar:

```jsonc
[{ "id", "task", "start_time", "duration", "num_steps",
   "model", "total_tokens", "total_cost", "status" }]   // status includes "running"
```

`GET /api/runs/{id}` → the full manifest:

```jsonc
{
  "run": {
    "id", "task", "start_time", "end_time", "duration_s",
    "status",   // running|completed|truncated|error|interrupted
    "live",     // status == "running" — drives polling
    "model", "num_steps",
    "totals": { "prompt_tokens", "completion_tokens", "total_tokens", "cost_usd" }
  },
  "steps": [{
    "step_num", "state",                 // "complete" | "active"
    "start_time", "end_time", "model",
    "context_window",                    // fraction 0..1 (or null)
    "tokens": { "prompt", "completion", "total" },
    "cost_usd",
    "video": { "clip_url", "duration_s" } | null,        // clip_url is already "/api/runs/{id}/video/{clip}"
    "actions": [{ "index", "text", "skill_name", "params", "status",
                  "video": { "start_s", "end_s" } | null }],   // clip-relative seconds
    "program": { "name", "code" } | null,
    "reasoning",
    "llm_input": { "messages": [...],    // TEXT ONLY — base64 image parts were stripped (1e)
                   "images": [...] },    // run-relative paths, e.g. "images/step000000_0.jpeg"
    "llm_output_raw"
  }]
}
```

Three contract details that shape the UI and are easy to get wrong:

- **`clip_url` is already a server-absolute path** (`/api/runs/{id}/video/{clip}`). With the dev
  proxy below, drop it straight into `<video src>` — don't re-prefix it.
- **Screenshots live in `llm_input.images`, not in `messages`.** The messages are text-only
  (1e strips base64). Render the step's screenshots from `images[]`, converting each
  run-relative path to the image endpoint: `images/foo.jpeg` → `/api/runs/{id}/images/foo.jpeg`.
- **`context_window` is a fraction** (0..1). Multiply by 100 for the percent bar; it may be
  `null` when the model isn't in `model_pricing.json`.

> **Two `video` objects, two meanings.** `step.video` = the whole step clip (`clip_url` +
> `duration_s`). `action.video` = a `{start_s, end_s}` window *within* that clip (clip-relative
> seconds, from 1e Edit 2). The player seeks inside the step clip using the action window;
> `action.video` is `null` when per-action timing isn't available (older runs) — those actions
> render but aren't click-to-seek.

---

## Backend layout (recap) + frontend layout

```
viewer/
  backend/          # Part 2 (done)
  frontend/         # this step
    src/
      lib/
        api.ts        # SWR hooks + fetcher + TS types
        format.ts     # cost/duration/url helpers
      components/
        RunSidebar.tsx
        StepPanel.tsx
        VideoPlayer.tsx     # the meaty part: per-action seek
        LlmInput.tsx
        LlmOutput.tsx
        JsonTree.tsx
        Analytics.tsx
        ui/                 # shadcn components land here
      App.tsx
      main.tsx
      index.css
    vite.config.ts
```

---

## Scaffold (Vite + Tailwind v4 + shadcn)

From `viewer/`:

```bash
npm create vite@latest frontend -- --template react-ts
cd frontend
npm install

# Tailwind v4 (Vite plugin) + the @ alias deps
npm install tailwindcss @tailwindcss/vite
npm install -D @types/node

# data + viz + JSON tree
npm install swr recharts @uiw/react-json-view
```

Replace `src/index.css` with the single Tailwind v4 import (shadcn `init` appends its theme
variables here):

```css
@import "tailwindcss";
```

Set up the `@/*` alias in **both** `tsconfig.json` and `tsconfig.app.json`:

```jsonc
{ "compilerOptions": { "paths": { "@/*": ["./src/*"] } } }
```

> **Don't add `baseUrl`.** shadcn's docs still show `"baseUrl": "."`, but TypeScript 7 deprecates
> it (`tsc -b` errors with TS5101). Modern `moduleResolution: "bundler"` resolves `paths` relative
> to the config file, so `paths` alone is enough — the Vite alias above handles it at runtime.

`vite.config.ts` — Tailwind plugin, the `@` alias, **and a dev proxy** so the app can use
relative `/api/...` everywhere (matching `clip_url` / image paths verbatim and sidestepping CORS
in dev):

```typescript
import path from "path"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"
import { defineConfig } from "vite"

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(__dirname, "./src") } },
  server: {
    proxy: { "/api": "http://localhost:8000" },   // FastAPI from Part 2
  },
})
```

Then init shadcn and add the components this UI uses:

```bash
npx shadcn@latest init -t vite -p nova -y
npx shadcn@latest add collapsible resizable tabs card badge scroll-area progress separator button -y
```

> **CLI flags matter.** The current `shadcn` CLI prompts for a *preset* and `-y` alone won't skip
> it; pass `-p nova` (Lucide/Geist) explicitly. The bare `-d`/`--defaults` flag forces a **Next**
> template, and `-b` now selects a component-library base (`radix`/`base`), not a color — so spell
> out `-t vite -p nova`. The init step rewrites `src/index.css` with the theme variables (your
> `@import "tailwindcss";` stays at the top).

> The backend already allows CORS from `http://localhost:5173`, so a direct cross-origin fetch
> works too. The proxy is still preferred in dev: every `clip_url` and image path is a relative
> `/api/...`, so the proxy means components never hardcode a backend origin.

---

## Data layer (`src/lib/api.ts`)

One fetcher, two hooks. The trick for **live mode** is SWR's `refreshInterval` accepting a
*function of the latest data* — return a poll interval while the run is live, `0` once it's
terminal, so polling stops on its own with no extra state.

```typescript
import useSWR from "swr"

export interface RunSummary {
  id: string; task: string; start_time: number | null; duration: number | null
  num_steps: number; model: string | null; total_tokens: number
  total_cost: number | null; status: string
}

export interface ActionItem {
  index: number; text: string; skill_name: string | null
  params: Record<string, unknown>; status: string
  video: { start_s: number; end_s: number } | null
}

export interface Step {
  step_num: number; state: "complete" | "active"
  start_time: number | null; end_time: number | null; model: string | null
  context_window: number | null
  tokens: { prompt: number | null; completion: number | null; total: number | null }
  cost_usd: number | null
  video: { clip_url: string; duration_s: number | null } | null
  actions: ActionItem[]
  program: { name: string | null; code: string } | null
  reasoning: string
  llm_input: { messages: unknown[]; images: string[] }
  llm_output_raw: string | null
}

export interface Manifest {
  run: {
    id: string; task: string; start_time: number | null; end_time: number | null
    duration_s: number | null; status: string; live: boolean
    model: string | null; num_steps: number
    totals: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number | null }
  }
  steps: Step[]
}

const fetcher = async (url: string) => {
  const res = await fetch(url)
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
  return res.json()
}

const POLL_MS = 3000

// List: poll while ANY run is still running; otherwise stop.
export function useRuns() {
  return useSWR<RunSummary[]>("/api/runs", fetcher, {
    refreshInterval: (data) => (data?.some((r) => r.status === "running") ? POLL_MS : 0),
  })
}

// Manifest: poll while this run is live; stop the moment it goes terminal.
export function useRun(runId: string | null) {
  return useSWR<Manifest>(runId ? `/api/runs/${runId}` : null, fetcher, {
    refreshInterval: (data) => (data?.run.live ? POLL_MS : 0),
  })
}
```

Small URL helpers (`src/lib/format.ts`):

```typescript
// "images/step000000_0.jpeg" (run-relative) -> "/api/runs/{id}/images/step000000_0.jpeg"
export const imageUrl = (runId: string, p: string) =>
  `/api/runs/${runId}/images/${p.split("/").pop()}`

export const fmtCost = (c: number | null | undefined) =>
  c == null ? "—" : `$${c.toFixed(4)}`

export const fmtDuration = (s: number | null | undefined) =>
  s == null ? "—" : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`

export const fmtPct = (frac: number | null | undefined) =>
  frac == null ? "—" : `${(frac * 100).toFixed(1)}%`
```

> `useRun(null)` passes a `null` key, which SWR treats as "don't fetch" — exactly what we want
> before a run is selected. No extra guards.

---

## App shell & selection state (`src/App.tsx`)

Two pieces of state — the selected run id and step number — held at the top and threaded down.
(Keep it in `useState`; promote to URL search params later if you want shareable links.)

```tsx
import { useState } from "react"
import { ResizablePanel, ResizablePanelGroup, ResizableHandle } from "@/components/ui/resizable"
import { RunSidebar } from "@/components/RunSidebar"
import { StepPanel } from "@/components/StepPanel"
import { useRun } from "@/lib/api"

export default function App() {
  const [runId, setRunId] = useState<string | null>(null)
  const [stepNum, setStepNum] = useState<number | null>(null)
  const { data: manifest } = useRun(runId)

  const step = manifest?.steps.find((s) => s.step_num === stepNum) ?? null

  return (
    <ResizablePanelGroup orientation="horizontal" className="h-screen">
      <ResizablePanel defaultSize={22} minSize={16}>
        <RunSidebar
          selectedRun={runId}
          selectedStep={stepNum}
          onSelect={(r, s) => { setRunId(r); setStepNum(s) }}
        />
      </ResizablePanel>
      <ResizableHandle withHandle />
      <ResizablePanel defaultSize={78}>
        <StepPanel manifest={manifest ?? null} step={step} />
      </ResizablePanel>
    </ResizablePanelGroup>
  )
}
```

> **`orientation`, not `direction`.** The current shadcn `resizable` wraps the newer
> `react-resizable-panels` API (`Group`/`Separator`), whose group takes `orientation="horizontal"`.
> The older shadcn snippet's `direction="horizontal"` is a type error against this version.

> When the open run is `live`, SWR refreshes `manifest` on the poll interval. New steps appear in
> the sidebar automatically; the selected step object is re-derived each render, so an `active`
> step flips to `complete` (and gains its clip) without any manual refetch.

---

## Run/step sidebar (`RunSidebar.tsx`)

`useRuns()` for the list; each run is a shadcn `Collapsible` that expands to its steps. Show a
**live badge** for `status === "running"`, and color the status otherwise.

```tsx
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Badge } from "@/components/ui/badge"
import { useRuns, useRun } from "@/lib/api"

function RunSteps({ runId, selectedStep, onSelect }: {
  runId: string; selectedStep: number | null; onSelect: (s: number) => void
}) {
  const { data } = useRun(runId)   // SWR dedupes — same key as App, one request
  return (
    <ul className="pl-4">
      {data?.steps.map((s) => (
        <li key={s.step_num}>
          <button
            onClick={() => onSelect(s.step_num)}
            className={`w-full text-left text-sm py-1 ${
              selectedStep === s.step_num ? "font-semibold text-primary" : ""
            }`}
          >
            Step {s.step_num}
            {s.state === "active" && <Badge variant="outline" className="ml-2">running</Badge>}
          </button>
        </li>
      ))}
    </ul>
  )
}

export function RunSidebar({ selectedRun, selectedStep, onSelect }: {
  selectedRun: string | null; selectedStep: number | null
  onSelect: (run: string, step: number) => void
}) {
  const { data: runs } = useRuns()
  return (
    <ScrollArea className="h-full p-2">
      {runs?.map((run) => (
        <Collapsible key={run.id} defaultOpen={run.id === selectedRun}>
          <CollapsibleTrigger className="flex w-full items-center justify-between py-2">
            <span className="truncate text-sm">{run.task}</span>
            {run.status === "running"
              ? <Badge className="animate-pulse">live</Badge>
              : <Badge variant="secondary">{run.status}</Badge>}
          </CollapsibleTrigger>
          <CollapsibleContent>
            <RunSteps
              runId={run.id}
              selectedStep={selectedRun === run.id ? selectedStep : null}
              onSelect={(s) => onSelect(run.id, s)}
            />
          </CollapsibleContent>
        </Collapsible>
      ))}
    </ScrollArea>
  )
}
```

> SWR's request **deduping** means `RunSteps` calling `useRun(runId)` and `App` calling
> `useRun(runId)` share one network request and one cache entry — expanding a run in the sidebar
> doesn't double-fetch.

---

## Main panel (`StepPanel.tsx`)

Totals header + the video on top, tabbed I/O below. Handle the no-selection and `active` states
explicitly.

```tsx
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs"
import { VideoPlayer } from "@/components/VideoPlayer"
import { LlmInput } from "@/components/LlmInput"
import { LlmOutput } from "@/components/LlmOutput"
import { Analytics } from "@/components/Analytics"
import { fmtCost, fmtDuration } from "@/lib/format"
import type { Manifest, Step } from "@/lib/api"

export function StepPanel({ manifest, step }: { manifest: Manifest | null; step: Step | null }) {
  if (!manifest) return <div className="grid h-full place-items-center text-muted-foreground">Select a run</div>

  const { run } = manifest
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-4 border-b px-4 py-2 text-sm">
        <span className="font-semibold">{run.task}</span>
        <span>{run.model}</span>
        <span>{run.num_steps} steps</span>
        <span>{fmtDuration(run.duration_s)}</span>
        <span>{fmtCost(run.totals.cost_usd)}</span>
        <span>{run.totals.total_tokens.toLocaleString()} tok</span>
      </header>

      {!step ? (
        <div className="grid flex-1 place-items-center text-muted-foreground">Select a step</div>
      ) : step.state === "active" ? (
        <div className="grid flex-1 place-items-center text-muted-foreground">
          Step {step.step_num} in progress…
        </div>
      ) : (
        <div className="flex flex-1 flex-col overflow-hidden">
          <VideoPlayer runId={run.id} step={step} />
          <Tabs defaultValue="input" className="flex-1 overflow-hidden">
            <TabsList className="mx-4 mt-2">
              <TabsTrigger value="input">LLM Input</TabsTrigger>
              <TabsTrigger value="output">Output</TabsTrigger>
              <TabsTrigger value="analytics">Analytics</TabsTrigger>
            </TabsList>
            <TabsContent value="input" className="h-full overflow-auto p-4">
              <LlmInput runId={run.id} step={step} />
            </TabsContent>
            <TabsContent value="output" className="h-full overflow-auto p-4">
              <LlmOutput step={step} />
            </TabsContent>
            <TabsContent value="analytics" className="h-full overflow-auto p-4">
              <Analytics manifest={manifest} step={step} />
            </TabsContent>
          </Tabs>
        </div>
      )}
    </div>
  )
}
```

---

## Per-action video seek (`VideoPlayer.tsx`)

This is the core interaction. The step clip plays in a `<video>`; clicking an action seeks to its
clip-relative `[start_s, end_s]` and (optionally) loops within that window. The currently-playing
action is highlighted via `timeupdate`.

```tsx
import { useRef, useState } from "react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { Step } from "@/lib/api"

export function VideoPlayer({ runId: _runId, step }: { runId: string; step: Step }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [active, setActive] = useState<number | null>(null)
  const [loop, setLoop] = useState(false)
  const windowRef = useRef<{ start: number; end: number } | null>(null)

  if (!step.video) return null

  const seekTo = (a: Step["actions"][number]) => {
    if (!a.video || !videoRef.current) return
    windowRef.current = { start: a.video.start_s, end: a.video.end_s }
    setActive(a.index)
    videoRef.current.currentTime = a.video.start_s
    void videoRef.current.play()
  }

  const onTimeUpdate = () => {
    const v = videoRef.current
    if (!v) return
    const t = v.currentTime
    // Stop/loop at the end of the active action's window.
    const w = windowRef.current
    if (w && t >= w.end) {
      if (loop) v.currentTime = w.start
      else { v.pause(); windowRef.current = null }
    }
    // Highlight whichever action window currently contains the playhead.
    const hit = step.actions.find((a) => a.video && t >= a.video.start_s && t < a.video.end_s)
    setActive(hit?.index ?? null)
  }

  return (
    <div className="flex flex-col gap-2 p-4">
      <video
        ref={videoRef}
        src={step.video.clip_url}   // already "/api/runs/{id}/video/{clip}"
        controls
        onTimeUpdate={onTimeUpdate}
        className="max-h-[55vh] w-full rounded bg-black object-contain"
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant={loop ? "default" : "outline"} onClick={() => setLoop((l) => !l)}>
          Loop
        </Button>
        {step.actions.map((a) => (
          <button key={a.index} onClick={() => seekTo(a)} disabled={!a.video}>
            <Badge
              variant={active === a.index ? "default" : "secondary"}
              className={a.video ? "cursor-pointer" : "opacity-50"}
            >
              {a.skill_name ?? a.text}
            </Badge>
          </button>
        ))}
      </div>
    </div>
  )
}
```

Notes:

- The window-bound check lives in a `ref` (`windowRef`), not state, so the `timeupdate` handler
  reads the latest value without being re-created each render.
- Actions without `a.video` (no per-action timing) render disabled — they're informational, not
  seekable. This is the documented older-run fallback.
- Seeking needs HTTP Range from the backend (it returns `206`); that's already implemented in
  Part 2.

---

## LLM I/O panels

### Input (`LlmInput.tsx`) — messages (text) + the step's screenshots

Remember: `messages` are **text-only**; screenshots come from `step.llm_input.images`.

```tsx
import { imageUrl } from "@/lib/format"
import { JsonTree } from "@/components/JsonTree"
import type { Step } from "@/lib/api"

export function LlmInput({ runId, step }: { runId: string; step: Step }) {
  return (
    <div className="space-y-4">
      {step.llm_input.images.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {step.llm_input.images.map((p) => (
            <img key={p} src={imageUrl(runId, p)} className="max-h-48 rounded border" />
          ))}
        </div>
      )}
      <JsonTree data={step.llm_input.messages} />
    </div>
  )
}
```

### Output (`LlmOutput.tsx`) — reasoning / program / actions

```tsx
import { Card } from "@/components/ui/card"
import type { Step } from "@/lib/api"

export function LlmOutput({ step }: { step: Step }) {
  return (
    <div className="space-y-4">
      <Card className="p-3">
        <h3 className="mb-1 text-sm font-semibold">Reasoning</h3>
        <p className="whitespace-pre-wrap text-sm">{step.reasoning}</p>
      </Card>
      {step.program && (
        <Card className="p-3">
          <h3 className="mb-1 text-sm font-semibold">Program — {step.program.name}</h3>
          <pre className="overflow-auto rounded bg-muted p-2 text-xs"><code>{step.program.code}</code></pre>
        </Card>
      )}
      <Card className="p-3">
        <h3 className="mb-1 text-sm font-semibold">Actions</h3>
        <ol className="list-decimal pl-5 text-sm">
          {step.actions.map((a) => <li key={a.index}><code>{a.text}</code></li>)}
        </ol>
      </Card>
    </div>
  )
}
```

> For syntax-highlighted program code, swap the `<pre><code>` for a highlighter (e.g. `shiki` or
> `react-syntax-highlighter`). Plain `<pre>` is fine to start — `program.code` already preserves
> indentation.

### JSON tree (`JsonTree.tsx`)

Thin wrapper over `@uiw/react-json-view`, expanded by default and collapsible — used for the raw
messages and anywhere you want to inspect structured JSON.

```tsx
import JsonView from "@uiw/react-json-view"

export function JsonTree({ data }: { data: unknown }) {
  return <JsonView value={data as object} collapsed={2} className="text-xs" />
}
```

---

## Analytics (`Analytics.tsx`)

Per-step context-window bar + cost, and a per-run token/cost trend (recharts). `context_window`
is already a 0..1 fraction.

```tsx
import { Progress } from "@/components/ui/progress"
import { LineChart, Line, XAxis, YAxis, Tooltip, ResponsiveContainer } from "recharts"
import { fmtCost, fmtPct } from "@/lib/format"
import type { Manifest, Step } from "@/lib/api"

export function Analytics({ manifest, step }: { manifest: Manifest; step: Step }) {
  const trend = manifest.steps.map((s) => ({
    step: s.step_num,
    tokens: s.tokens.total ?? 0,
    cost: s.cost_usd ?? 0,
  }))

  return (
    <div className="space-y-6">
      <div>
        <div className="mb-1 flex justify-between text-sm">
          <span>Context window</span><span>{fmtPct(step.context_window)}</span>
        </div>
        <Progress value={(step.context_window ?? 0) * 100} />
      </div>

      <div className="flex gap-6 text-sm">
        <div>Step cost: <b>{fmtCost(step.cost_usd)}</b></div>
        <div>Prompt: <b>{step.tokens.prompt?.toLocaleString() ?? "—"}</b></div>
        <div>Completion: <b>{step.tokens.completion?.toLocaleString() ?? "—"}</b></div>
      </div>

      <div className="h-48">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={trend}>
            <XAxis dataKey="step" /><YAxis /><Tooltip />
            <Line type="monotone" dataKey="tokens" />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  )
}
```

---

## Live mode — how it all updates

There's no streaming and no manual refetch logic; SWR's data-driven `refreshInterval` (set in
`api.ts`) does the work:

- **Run list** polls every `POLL_MS` while any run's `status === "running"`, then stops.
- **Open manifest** polls while `run.live`, then stops the instant the run goes terminal.
- Because `App` re-derives the selected `step` from the freshest manifest each render, an `active`
  step automatically becomes `complete` and swaps its "in progress…" placeholder for the seekable
  player once the backend cuts the clip — no component-level effects needed.

The backend's mtime/size-aware cache (Part 2) guarantees a polling client never sees a stale
manifest for a running run.

---

## Run it

Two terminals from the repo root:

```bash
# backend (Part 2)
uv run uvicorn viewer.backend.app:app --reload --port 8000

# frontend
cd viewer/frontend && npm run dev      # http://localhost:5173
```

---

## Verify it works

- The sidebar lists runs newest-first; expanding one shows its steps.
- Selecting a finished step shows its clip; the action chips below seek the video — clicking one
  jumps to that action and (with **Loop** on) repeats just that window; the chip highlights as the
  playhead crosses its range.
- **LLM Input** shows the step's screenshots (from `images[]`) above the message JSON tree;
  **Output** shows reasoning, the generated program (when present), and the action list.
- **Analytics** shows a context-window bar matching `context_window * 100`, the step's cost, and a
  token trend across steps.
- For a **running** run: a `live` badge shows in the sidebar, new steps appear within a few
  seconds without reloading, and the executing step shows "in progress…"; when it finishes the
  player appears. Polling stops once the run is terminal (watch the network tab).

---

## Gotchas & notes

- **Don't re-prefix `clip_url`.** It's already `/api/runs/{id}/video/{clip}`; the dev proxy maps
  `/api` to the backend. Wrapping it again (`/api/api/...`) is the most common 404 here.
- **Screenshots are not in `messages`.** They were stripped to text in 1e; always read
  `step.llm_input.images` and build the URL with `imageUrl(runId, path)`.
- **`context_window` / `cost_usd` can be `null`** (model missing from `model_pricing.json`, or no
  native cost). Render "—" / empty bar, never `NaN`.
- **Per-action seek is opt-in per action.** `action.video === null` (older runs without 1e Edit 2
  timing) → render the chip disabled; the step clip still plays end-to-end.
- **`timeupdate` fires ~4×/sec**, so seek windows are accurate to ~250 ms — fine for action
  highlighting; don't expect frame precision.
- **Active/0-frame steps have `video === null`.** Guard before rendering the player (the panel
  already shows a placeholder for `state === "active"`).
- **SWR dedupes by key**, so multiple `useRun(id)` callers (App + sidebar) share one request —
  safe to call the hook wherever you need the data.

---

## Done when

- [ ] `viewer/frontend` scaffolded (Vite + TS + Tailwind v4 + shadcn); `swr`, `recharts`,
      `@uiw/react-json-view` installed; dev proxy maps `/api` → `:8000`.
- [ ] Sidebar lists runs (newest first), expands to steps, and shows a live badge for running runs.
- [ ] Selecting a step plays its clip; action chips seek to `[start_s, end_s]` with active-action
      highlight and a loop toggle; actions without timing render disabled.
- [ ] LLM **Input** (screenshots from `images[]` + message JSON tree) and **Output**
      (reasoning / program / actions) render for a complete step.
- [ ] Analytics shows the context-window bar, per-step cost/tokens, and a per-step trend chart;
      a per-run totals header is visible.
- [ ] Running runs poll via SWR (`refreshInterval` driven by `live`) and **stop** polling when
      terminal; the active step shows an "in progress" placeholder and swaps to the player on
      completion.

That completes the Stalley Log Viewer: instrumented runs (Part 1) → structured FastAPI backend
(Part 2) → this browsing/analytics frontend (Part 3).
```

