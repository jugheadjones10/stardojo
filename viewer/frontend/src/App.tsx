import { useEffect, useState } from "react"
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar"
import { TooltipProvider } from "@/components/ui/tooltip"
import { RunSidebar } from "@/components/RunSidebar"
import { StepSidebar } from "@/components/StepSidebar"
import { StepPanel } from "@/components/StepPanel"
import { FixtureSidebar } from "@/components/FixtureSidebar"
import { FixtureDetail } from "@/components/FixtureDetail"
import type { View } from "@/components/ViewSwitch"
import { useRun } from "@/lib/api"

function RunsView({ onViewChange }: { onViewChange: (v: View) => void }) {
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
    <>
      <RunSidebar
        selectedRun={runId}
        onSelect={(r) => {
          setRunId(r)
          setStepNum(null) // reset so the effect lands on the new run's first step
        }}
        view="runs"
        onViewChange={onViewChange}
      />
      {manifest && (
        <StepSidebar manifest={manifest} selectedStep={stepNum} onSelect={setStepNum} />
      )}
      <SidebarInset>
        <StepPanel
          manifest={manifest ?? null}
          step={step}
          onDeleted={() => {
            setRunId(null)
            setStepNum(null)
          }}
        />
      </SidebarInset>
    </>
  )
}

function FixturesView({ onViewChange }: { onViewChange: (v: View) => void }) {
  const [fixtureId, setFixtureId] = useState<string | null>(null)
  return (
    <>
      <FixtureSidebar
        selectedFixture={fixtureId}
        onSelect={setFixtureId}
        view="fixtures"
        onViewChange={onViewChange}
      />
      <SidebarInset>
        <FixtureDetail fixtureId={fixtureId} />
      </SidebarInset>
    </>
  )
}

export default function App() {
  const [view, setView] = useState<View>("runs")

  return (
    <TooltipProvider delayDuration={300}>
      <SidebarProvider>
        {view === "runs" ? (
          <RunsView onViewChange={setView} />
        ) : (
          <FixturesView onViewChange={setView} />
        )}
      </SidebarProvider>
    </TooltipProvider>
  )
}
