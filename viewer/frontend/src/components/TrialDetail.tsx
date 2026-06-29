import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Badge } from "@/components/ui/badge"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Transcript } from "@/components/Transcript"
import { CodeBlock } from "@/components/CodeBlock"
import { fmtCost, fmtInt, fmtLatency } from "@/lib/format"
import { useTrial } from "@/lib/api"

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
        {title}
      </h3>
      {children}
    </div>
  )
}

export function TrialDetail({
  fixtureId,
  trialId,
  onClose,
}: {
  fixtureId: string
  trialId: string | null
  onClose: () => void
}) {
  const { data: trial, isLoading } = useTrial(fixtureId, trialId)

  return (
    <Sheet open={!!trialId} onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="flex w-full flex-col gap-0 data-[side=right]:sm:max-w-[900px] data-[side=right]:lg:max-w-[1080px]">
        <SheetHeader>
          <SheetTitle className="truncate font-mono text-sm">{trialId}</SheetTitle>
        </SheetHeader>

        <ScrollArea className="min-h-0 flex-1">
          <div className="w-full min-w-0 max-w-full space-y-5 p-4">
            {isLoading && <p className="text-sm text-muted-foreground">Loading…</p>}

            {trial && (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="outline">{trial.model}</Badge>
                  <Badge variant="secondary">{trial.prompt_version}</Badge>
                  <Badge variant={trial.error ? "destructive" : "secondary"}>
                    {trial.error ? "error" : "ok"}
                  </Badge>
                  <Badge variant="outline">{fmtInt(trial.usage?.total_tokens)} tok</Badge>
                  <Badge variant="outline">{fmtCost(trial.cost_usd)}</Badge>
                  <Badge variant="outline">{fmtLatency(trial.latency_ms)}</Badge>
                </div>

                {trial.render_drift && (
                  <p className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-400">
                    Renderer drift: the prompt re-rendered now differs from what this trial sent.
                  </p>
                )}

                {trial.error && (
                  <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
                    {trial.error}
                  </p>
                )}

                {trial.program && (
                  <Section title={`Program${trial.program.name ? ` · ${trial.program.name}` : ""}`}>
                    <CodeBlock code={trial.program.code} />
                  </Section>
                )}

                <Section title="Actions">
                  {trial.actions?.length ? (
                    <ul className="space-y-1 font-mono text-xs">
                      {trial.actions.map((a, i) => (
                        <li key={i} className="rounded bg-muted/30 px-2 py-1 break-words">{a}</li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-sm text-muted-foreground">—</p>
                  )}
                </Section>

                {trial.reasoning && (
                  <Section title="Reasoning">
                    <p className="whitespace-pre-wrap text-sm">{trial.reasoning}</p>
                  </Section>
                )}

                <Section title="Raw response">
                  <details className="rounded-md border bg-muted/20 p-2 text-xs">
                    <summary className="cursor-pointer select-none text-muted-foreground">
                      Show raw response
                    </summary>
                    <pre className="mt-2 max-w-full whitespace-pre-wrap break-words">{trial.raw_response}</pre>
                  </details>
                </Section>

                <Section title="Prompt (rendered on demand)">
                  <Transcript messages={trial.prompt_messages} />
                </Section>
              </>
            )}
          </div>
        </ScrollArea>
      </SheetContent>
    </Sheet>
  )
}
