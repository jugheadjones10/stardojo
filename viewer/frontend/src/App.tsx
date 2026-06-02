import { useEffect, useState } from "react"
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { RunSidebar } from "@/components/RunSidebar"
import { StepSidebar } from "@/components/StepSidebar"
import { StepPanel } from "@/components/StepPanel"
import { useRun } from "@/lib/api"

export default function App() {
  const [runId, setRunId] = useState<string | null>(null)
  const [stepNum, setStepNum] = useState<number | null>(null)
  const { data: manifest } = useRun(runId)

  // When a run opens (step not yet chosen), land on its first step.
  useEffect(() => {
    if (manifest && stepNum === null && manifest.steps.length > 0) {
      setStepNum(manifest.steps[0].step_num)
    }
  }, [manifest, stepNum])

  const step = manifest?.steps.find((s) => s.step_num === stepNum) ?? null

  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
        <RunSidebar
          selectedRun={runId}
          onSelect={(r) => {
            setRunId(r)
            setStepNum(null) // reset so the effect lands on the new run's first step
          }}
        />
        {manifest && (
          <StepSidebar
            manifest={manifest}
            selectedStep={stepNum}
            onSelect={setStepNum}
          />
        )}
        <SidebarInset>
          <StepPanel manifest={manifest ?? null} step={step} />
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  )
}
