import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { CodeBlock } from "@/components/CodeBlock"
import { CopyButton } from "@/components/CopyButton"
import { SubfunctionRefinements } from "@/components/SubfunctionRefinements"
import type { Step } from "@/lib/api"

export function LlmOutput({ step }: { step: Step }) {
  return (
    <div className="space-y-4">
      {step.plan && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium">Plan</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="whitespace-pre-wrap text-sm leading-relaxed">{step.plan}</p>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Reasoning</CardTitle>
        </CardHeader>
        <CardContent>
          <p className="whitespace-pre-wrap text-sm leading-relaxed">{step.reasoning}</p>
        </CardContent>
      </Card>

      {step.program && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium">
              Program
              {step.program.name && (
                <code className="ml-2 rounded bg-muted px-1.5 py-0.5 text-xs font-normal">
                  {step.program.name}
                </code>
              )}
            </CardTitle>
            <CardAction>
              <CopyButton text={step.program.code} label="Copy program" />
            </CardAction>
          </CardHeader>
          <CardContent>
            <CodeBlock code={step.program.code} className="bg-muted" />
          </CardContent>
        </Card>
      )}

      <SubfunctionRefinements refinements={step.refinements} />

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Actions</CardTitle>
        </CardHeader>
        <CardContent>
          <ol className="space-y-1 text-sm">
            {step.actions.map((a) => (
              <li key={a.index} className="flex gap-2">
                <span className="text-muted-foreground tabular-nums">{a.index + 1}.</span>
                <code className="break-all">{a.text}</code>
              </li>
            ))}
          </ol>
        </CardContent>
      </Card>
    </div>
  )
}
