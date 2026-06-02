import type { ComponentType } from "react"
import { Clock, Coins, Cpu, Hash, Inbox, Layers, Loader2, MousePointerClick } from "lucide-react"
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs"
import { VideoPlayer } from "@/components/VideoPlayer"
import { LlmInput } from "@/components/LlmInput"
import { LlmOutput } from "@/components/LlmOutput"
import { Analytics } from "@/components/Analytics"
import { StatusBadge } from "@/components/StatusBadge"
import { fmtCost, fmtDuration } from "@/lib/format"
import type { Manifest, Step } from "@/lib/api"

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
}: {
  manifest: Manifest | null
  step: Step | null
}) {
  const run = manifest?.run

  return (
    <div className="flex h-svh flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b px-4">
        {run ? (
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="truncate text-sm font-semibold">{run.task}</h1>
            <StatusBadge status={run.status} />
            {step && (
              <span className="text-sm text-muted-foreground">
                / Step {step.step_num}
              </span>
            )}
          </div>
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
      ) : step.state === "active" ? (
        <EmptyState
          icon={Loader2}
          title={`Step ${step.step_num} in progress…`}
          hint="The clip and outputs appear once the step finishes."
          busy
        />
      ) : (
        <div className="flex-1 overflow-y-auto">
          <VideoPlayer step={step} />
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
