import { useEffect, useState } from "react"
import { Inbox } from "lucide-react"
import goat from "@/assets/goat.png"
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { JsonTree } from "@/components/JsonTree"
import { TrialsTable } from "@/components/TrialsTable"
import { TrialDetail } from "@/components/TrialDetail"
import { useFixture, useTrials, type FixtureDetail as Fixture } from "@/lib/api"

const fixtureImageUrl = (id: string, p: string) =>
  `/api/fixtures/${id}/images/${p.split("/").pop()}`

function ContextTab({ fixture }: { fixture: Fixture }) {
  const params = fixture.params as Record<string, unknown>
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Task</CardTitle>
        </CardHeader>
        <CardContent className="whitespace-pre-wrap text-sm text-muted-foreground">
          {String(params["task_description"] ?? "—")}
        </CardContent>
      </Card>

      {fixture.images.length > 0 && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium">Screenshots</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            {fixture.images.map((p) => (
              <img
                key={p}
                src={fixtureImageUrl(fixture.id, p)}
                alt="fixture screenshot"
                className="max-h-48 rounded-md border"
              />
            ))}
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Skill library</CardTitle>
        </CardHeader>
        <CardContent>
          <JsonTree data={params["skill_library"]} collapsed />
        </CardContent>
      </Card>
    </div>
  )
}

export function FixtureDetail({ fixtureId }: { fixtureId: string | null }) {
  const { data: fixture } = useFixture(fixtureId)
  const { data: trials } = useTrials(fixtureId)
  const [selectedTrial, setSelectedTrial] = useState<string | null>(null)

  // Reset the open trial whenever the fixture changes.
  useEffect(() => setSelectedTrial(null), [fixtureId])

  if (!fixtureId) {
    return (
      <div role="status" className="grid flex-1 place-items-center p-8 text-center">
        <div>
          <Inbox className="mx-auto size-10 text-muted-foreground/60" />
          <h2 className="mt-3 text-sm font-medium">No fixture selected</h2>
          <p className="mt-1 text-sm text-muted-foreground">Pick a fixture from the sidebar.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-svh flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b px-4">
        <img
          src={goat}
          alt=""
          className="size-4 shrink-0 [image-rendering:pixelated]"
        />
        <h1 className="truncate text-sm font-semibold">{fixture?.name ?? fixtureId}</h1>
        {fixture?.task && <Badge variant="secondary">{fixture.task.name}</Badge>}
        {fixture?.source && (
          <span className="truncate text-sm text-muted-foreground">
            / {fixture.source.run_id} · step {fixture.source.step_num}
          </span>
        )}
        {fixture?.prompt_version && (
          <Badge variant="outline" className="ml-auto">{fixture.prompt_version}</Badge>
        )}
      </header>

      <div className="flex-1 overflow-y-auto">
        <Tabs defaultValue="trials">
          <div className="sticky top-0 z-10 border-b bg-background/95 px-4 py-2 backdrop-blur">
            <TabsList>
              <TabsTrigger value="trials">
                Trials
                <span className="ml-1 text-muted-foreground">{trials?.length ?? 0}</span>
              </TabsTrigger>
              <TabsTrigger value="observation">Observation</TabsTrigger>
              <TabsTrigger value="context">Context</TabsTrigger>
            </TabsList>
          </div>

          <TabsContent value="trials" className="p-4">
            <TrialsTable
              trials={trials ?? []}
              selectedTrial={selectedTrial}
              onSelect={setSelectedTrial}
            />
          </TabsContent>
          <TabsContent value="observation" className="p-4">
            {fixture && <JsonTree data={fixture.params} collapsed={1} />}
          </TabsContent>
          <TabsContent value="context" className="p-4">
            {fixture && <ContextTab fixture={fixture} />}
          </TabsContent>
        </Tabs>
      </div>

      <TrialDetail
        fixtureId={fixtureId}
        trialId={selectedTrial}
        onClose={() => setSelectedTrial(null)}
      />
    </div>
  )
}
