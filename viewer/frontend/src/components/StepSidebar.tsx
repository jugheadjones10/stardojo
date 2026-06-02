import { CheckCircle2, Loader2 } from "lucide-react"
import { ScrollArea } from "@/components/ui/scroll-area"
import { StatusBadge } from "@/components/StatusBadge"
import { cn } from "@/lib/utils"
import type { Manifest } from "@/lib/api"

// A second, fixed-width sidebar listing the open run's steps. Intentionally not
// collapsible — it only exists while a run is selected.
export function StepSidebar({
  manifest,
  selectedStep,
  onSelect,
}: {
  manifest: Manifest
  selectedStep: number | null
  onSelect: (step: number) => void
}) {
  const { run, steps } = manifest

  return (
    <aside className="flex h-svh w-60 shrink-0 flex-col border-r bg-sidebar text-sidebar-foreground">
      <div className="flex h-14 shrink-0 flex-col justify-center gap-0.5 border-b px-4">
        <span className="truncate text-sm font-semibold" title={run.task}>
          {run.task}
        </span>
        <StatusBadge status={run.status} className="w-fit text-[10px]" />
      </div>

      <div className="px-2 pt-2 text-xs font-medium text-sidebar-foreground/70">
        Steps
        <span className="ml-1 tabular-nums">({steps.length})</span>
      </div>

      <ScrollArea className="flex-1">
        <nav className="space-y-0.5 p-2" aria-label="Steps">
          {steps.map((s) => {
            const active = s.step_num === selectedStep
            return (
              <button
                key={s.step_num}
                type="button"
                onClick={() => onSelect(s.step_num)}
                aria-current={active ? "true" : undefined}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm outline-hidden transition-colors",
                  "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:ring-2 focus-visible:ring-sidebar-ring",
                  active && "bg-sidebar-accent font-semibold text-sidebar-accent-foreground",
                )}
              >
                <span>Step {s.step_num}</span>
                {s.state === "active" ? (
                  <Loader2 className="ml-auto size-3.5 animate-spin text-primary" />
                ) : (
                  <CheckCircle2 className="ml-auto size-3.5 text-emerald-600/70" />
                )}
              </button>
            )
          })}
        </nav>
      </ScrollArea>
    </aside>
  )
}
