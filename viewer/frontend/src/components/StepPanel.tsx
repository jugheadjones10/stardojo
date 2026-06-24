import { useState, type ComponentType } from "react"
import {
  Bookmark,
  Clock,
  Coins,
  Cpu,
  Hash,
  Inbox,
  Layers,
  Loader2,
  MoreVertical,
  MousePointerClick,
  Repeat,
  Trash2,
} from "lucide-react"
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { VideoPlayer } from "@/components/VideoPlayer"
import { LlmInput } from "@/components/LlmInput"
import { LlmOutput } from "@/components/LlmOutput"
import { Analytics } from "@/components/Analytics"
import { StatusBadge } from "@/components/StatusBadge"
import { fmtCost, fmtDuration } from "@/lib/format"
import { deleteRun, saveFixture, saveReplay, type Manifest, type Step } from "@/lib/api"

function Stat({
  icon: Icon,
  label,
  value,
}: {
  icon: ComponentType<{ className?: string }>
  label: string
  value: string
}) {
  return (
    <div className="flex items-center gap-1.5 text-sm">
      <Icon className="size-4 text-muted-foreground" />
      <span className="text-muted-foreground">{label}</span>
      <span className="font-medium tabular-nums">{value}</span>
    </div>
  )
}

function EmptyState({
  icon: Icon,
  title,
  hint,
  busy,
}: {
  icon: ComponentType<{ className?: string }>
  title: string
  hint?: string
  busy?: boolean
}) {
  return (
    <div role="status" className="grid flex-1 place-items-center p-8 text-center">
      <div>
        <Icon className={`mx-auto size-10 text-muted-foreground/60 ${busy ? "animate-spin" : ""}`} />
        <h2 className="mt-3 text-sm font-medium">{title}</h2>
        {hint && <p className="mt-1 text-sm text-muted-foreground">{hint}</p>}
      </div>
    </div>
  )
}

export function StepPanel({
  manifest,
  step,
  onDeleted,
}: {
  manifest: Manifest | null
  step: Step | null
  onDeleted?: (runId: string) => void
}) {
  const run = manifest?.run
  const [deleting, setDeleting] = useState(false)
  const [saving, setSaving] = useState(false)

  async function handleDelete() {
    if (!run) return
    if (!window.confirm(`Delete run "${run.task}"? This cannot be undone.`)) return
    setDeleting(true)
    try {
      await deleteRun(run.id)
      onDeleted?.(run.id)
    } catch {
      window.alert("Failed to delete run.")
    } finally {
      setDeleting(false)
    }
  }

  async function handleSaveFixture() {
    if (!run || !step) return
    const name = window.prompt(
      `Save step ${step.step_num} as a fixture. Optional name:`,
      `${run.task} — step ${step.step_num}`,
    )
    if (name === null) return // cancelled
    setSaving(true)
    try {
      const fx = await saveFixture(run.id, step.step_num, name)
      window.alert(`Saved fixture: ${fx.id}`)
    } catch {
      window.alert("Failed to save fixture (is this a structured run?).")
    } finally {
      setSaving(false)
    }
  }

  async function handleSaveReplay() {
    if (!run || !step) return
    const name = window.prompt(
      `Save step ${step.step_num} OUTPUT (program + actions) as a reusable replay. Optional name:`,
      `${run.task} — step ${step.step_num} program`,
    )
    if (name === null) return // cancelled
    setSaving(true)
    try {
      const rp = await saveReplay(run.id, step.step_num, name)
      window.alert(`Saved replay: ${rp.id}\n\nReuse with:\n  --reuse-from ${rp.id}`)
    } catch {
      window.alert("Failed to save replay (does this step have a generated program?).")
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="flex h-svh flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b px-4">
        {run ? (
          <>
            <div className="flex min-w-0 items-center gap-2">
              <h1 className="truncate text-sm font-semibold">{run.task}</h1>
              <StatusBadge status={run.status} />
              {step && (
                <span className="text-sm text-muted-foreground">
                  / Step {step.step_num}
                </span>
              )}
            </div>
            <Button
              variant="outline"
              size="sm"
              className="ml-auto"
              onClick={handleSaveFixture}
              disabled={!step || step.state === "active" || saving}
            >
              <Bookmark />
              Save as fixture
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={handleSaveReplay}
              disabled={!step || step.state === "active" || !step.program || saving}
            >
              <Repeat />
              Save step output
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  aria-label="Run options"
                  disabled={deleting}
                >
                  <MoreVertical />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem variant="destructive" onSelect={handleDelete}>
                  <Trash2 />
                  Delete run
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        ) : (
          <span className="text-sm font-medium text-muted-foreground">
            Stalley Log Viewer
          </span>
        )}
      </header>

      {run && (
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 border-b bg-muted/30 px-4 py-2">
          <Stat icon={Cpu} label="model" value={run.model ?? "—"} />
          <Stat icon={Layers} label="steps" value={String(run.num_steps)} />
          <Stat icon={Clock} label="duration" value={fmtDuration(run.duration_s)} />
          <Stat icon={Coins} label="cost" value={fmtCost(run.totals.cost_usd)} />
          <Stat
            icon={Hash}
            label="tokens"
            value={run.totals.total_tokens.toLocaleString()}
          />
        </div>
      )}

      {!manifest ? (
        <EmptyState icon={Inbox} title="No run selected" hint="Pick a run from the sidebar to begin." />
      ) : !step ? (
        <EmptyState
          icon={MousePointerClick}
          title="No step selected"
          hint="Expand the run and choose a step."
        />
      ) : (
        <div className="flex-1 overflow-y-auto">
          <VideoPlayer step={step} />
          {step.state === "active" && (
            <div className="flex items-center gap-2 border-b bg-muted/30 px-4 py-2 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              Step {step.step_num} in progress
            </div>
          )}
          <Tabs defaultValue="input">
            <div className="sticky top-0 z-10 border-b bg-background/95 px-4 py-2 backdrop-blur supports-[backdrop-filter]:bg-background/75">
              <TabsList>
                <TabsTrigger value="input">LLM Input</TabsTrigger>
                <TabsTrigger value="output">Output</TabsTrigger>
                <TabsTrigger value="analytics">Analytics</TabsTrigger>
              </TabsList>
            </div>
            <TabsContent value="input" className="p-4">
              <LlmInput runId={run!.id} step={step} />
            </TabsContent>
            <TabsContent value="output" className="p-4">
              <LlmOutput step={step} />
            </TabsContent>
            <TabsContent value="analytics" className="p-4">
              <Analytics manifest={manifest} step={step} />
            </TabsContent>
          </Tabs>
        </div>
      )}
    </div>
  )
}
