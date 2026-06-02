import { useState } from "react"
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { imageUrl } from "@/lib/format"
import { JsonTree } from "@/components/JsonTree"
import { Transcript } from "@/components/Transcript"
import type { Step } from "@/lib/api"

export function LlmInput({ runId, step }: { runId: string; step: Step }) {
  const [view, setView] = useState<"readable" | "json">("readable")

  return (
    <div className="space-y-4">
      {step.llm_input.images.length > 0 && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium">
              Screenshots
              <span className="ml-2 font-normal text-muted-foreground">
                {step.llm_input.images.length}
              </span>
            </CardTitle>
          </CardHeader>
          <CardContent>
            <div className="flex flex-wrap gap-2">
              {step.llm_input.images.map((p) => (
                <img
                  key={p}
                  src={imageUrl(runId, p)}
                  alt={`step ${step.step_num} screenshot`}
                  className="max-h-48 rounded-md border"
                />
              ))}
            </div>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Prompt messages</CardTitle>
          <CardAction>
            <div className="flex rounded-md border p-0.5">
              <Button
                size="sm"
                variant={view === "readable" ? "secondary" : "ghost"}
                className="h-6 px-2 text-xs"
                onClick={() => setView("readable")}
              >
                Readable
              </Button>
              <Button
                size="sm"
                variant={view === "json" ? "secondary" : "ghost"}
                className="h-6 px-2 text-xs"
                onClick={() => setView("json")}
              >
                JSON
              </Button>
            </div>
          </CardAction>
        </CardHeader>
        <CardContent>
          {view === "readable" ? (
            <Transcript messages={step.llm_input.messages} />
          ) : (
            <JsonTree data={step.llm_input.messages} />
          )}
        </CardContent>
      </Card>
    </div>
  )
}
