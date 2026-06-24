import { useEffect, useState } from "react"
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Code2,
  GitBranch,
  XCircle,
} from "lucide-react"
import { Highlight, themes } from "prism-react-renderer"
import ReactDiffViewer, { DiffMethod } from "react-diff-viewer-continued"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardAction, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import { CodeBlock } from "@/components/CodeBlock"
import { CopyButton } from "@/components/CopyButton"
import type { SubfunctionRefinement } from "@/lib/api"

function useIsDark() {
  const [isDark, setIsDark] = useState(
    () => typeof document !== "undefined" && document.documentElement.classList.contains("dark"),
  )

  useEffect(() => {
    const root = document.documentElement
    const update = () => setIsDark(root.classList.contains("dark"))
    update()
    const observer = new MutationObserver(update)
    observer.observe(root, { attributes: true, attributeFilter: ["class"] })
    return () => observer.disconnect()
  }, [])

  return isDark
}

function HighlightedDiffLine({
  source,
  isDark,
}: {
  source: string
  isDark: boolean
}) {
  return (
    <Highlight
      code={source || " "}
      language="python"
      theme={isDark ? themes.vsDark : themes.vsLight}
    >
      {({ tokens, getTokenProps }) => (
        <span
          style={{
            display: "inline",
            font: "inherit",
          }}
        >
          {tokens[0]?.map((token, key) => (
            <span key={key} {...getTokenProps({ token })} />
          ))}
        </span>
      )}
    </Highlight>
  )
}

function AttemptCodeChanges({ refinement }: { refinement: SubfunctionRefinement }) {
  const [open, setOpen] = useState(false)
  const isDark = useIsDark()
  if (!refinement.code) return null

  const hasDiffBase = refinement.previous_code !== null
  const oldValue = refinement.previous_code ?? ""
  const newValue = refinement.code

  return (
    <Collapsible open={open} onOpenChange={setOpen} className="mt-3">
      <div className="flex items-center gap-2">
        <CollapsibleTrigger asChild>
          <Button
            variant="outline"
            size="sm"
            aria-expanded={open}
            className="h-7"
          >
            {open ? <ChevronDown /> : <ChevronRight />}
            <Code2 />
            {hasDiffBase ? "Code changes" : "Refined code"}
          </Button>
        </CollapsibleTrigger>
        <CopyButton text={refinement.code} label="Copy refined code" />
      </div>
      <CollapsibleContent>
        {hasDiffBase ? (
          <div className="mt-2 overflow-x-auto rounded-md border text-xs">
            <ReactDiffViewer
              oldValue={oldValue}
              newValue={newValue}
              splitView
              compareMethod={DiffMethod.LINES}
              disableWordDiff
              showDiffOnly
              extraLinesSurroundingDiff={3}
              useDarkTheme={isDark}
              leftTitle="Previous"
              rightTitle="Refined"
              hideLineNumbers={false}
              renderContent={(source) => (
                <HighlightedDiffLine source={source} isDark={isDark} />
              )}
              styles={{
                variables: {
                  light: {
                    diffViewerBackground: "var(--background)",
                    diffViewerColor: "var(--foreground)",
                    gutterBackground: "var(--muted)",
                    addedBackground: "color-mix(in oklch, var(--chart-1), transparent 70%)",
                    removedBackground: "color-mix(in oklch, var(--destructive), transparent 86%)",
                  },
                  dark: {
                    diffViewerBackground: "var(--background)",
                    diffViewerColor: "var(--foreground)",
                    gutterBackground: "var(--muted)",
                    addedBackground: "color-mix(in oklch, var(--chart-1), transparent 78%)",
                    removedBackground: "color-mix(in oklch, var(--destructive), transparent 80%)",
                  },
                },
                contentText: {
                  fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
                  fontSize: "0.75rem",
                  lineHeight: "1.45",
                  textDecoration: "none",
                },
              }}
            />
          </div>
        ) : (
          <CodeBlock code={refinement.code} className="mt-2 bg-muted" />
        )}
      </CollapsibleContent>
    </Collapsible>
  )
}

function AttemptRow({ refinement }: { refinement: SubfunctionRefinement }) {
  const statusIcon = refinement.refined ? CheckCircle2 : XCircle
  const StatusIcon = statusIcon

  return (
    <li className="relative border-l pl-4">
      <span className="absolute top-1.5 -left-[5px] size-2.5 rounded-full border bg-background" />
      <div className="rounded-md border bg-background p-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="outline">
            Attempt {refinement.attempt ?? "?"}
          </Badge>
          <code className="rounded bg-muted px-1.5 py-0.5 text-xs">
            {refinement.skill_name || "unknown_skill"}
          </code>
          <Badge variant={refinement.refined ? "secondary" : "destructive"}>
            <StatusIcon />
            {refinement.refined ? "refined" : "not refined"}
          </Badge>
        </div>

        {refinement.trigger_reason && (
          <p className="mt-2 text-sm">
            <span className="font-medium">Failure:</span>{" "}
            <span className="break-words text-muted-foreground">
              {refinement.trigger_reason}
            </span>
          </p>
        )}

        {refinement.failed_skill_name &&
          refinement.selected_skill_name &&
          refinement.failed_skill_name !== refinement.selected_skill_name && (
            <p className="mt-1 text-sm">
              <span className="font-medium">Selected target:</span>{" "}
              <code className="rounded bg-muted px-1.5 py-0.5 text-xs">
                {refinement.selected_skill_name}
              </code>{" "}
              <span className="text-muted-foreground">
                for failure in{" "}
              </span>
              <code className="rounded bg-muted px-1.5 py-0.5 text-xs">
                {refinement.failed_skill_name}
              </code>
            </p>
          )}

        {refinement.note && (
          <p className="mt-1 text-sm">
            <span className="font-medium">Note:</span>{" "}
            <span className="break-words text-muted-foreground">{refinement.note}</span>
          </p>
        )}

        <AttemptCodeChanges refinement={refinement} />
      </div>
    </li>
  )
}

export function SubfunctionRefinements({
  refinements,
}: {
  refinements: SubfunctionRefinement[]
}) {
  if (refinements.length === 0) return null

  const refinedCount = refinements.filter((r) => r.refined).length
  const failedCount = refinements.length - refinedCount

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm font-medium">
          <GitBranch className="size-4 text-muted-foreground" />
          Sub-function refinements
        </CardTitle>
        <CardAction>
          <div className="flex items-center gap-2">
            <Badge variant="secondary">{refinedCount} refined</Badge>
            {failedCount > 0 && (
              <Badge variant="destructive">{failedCount} failed</Badge>
            )}
          </div>
        </CardAction>
      </CardHeader>
      <CardContent>
        <ol className="space-y-3">
          {refinements.map((refinement, index) => (
            <AttemptRow
              key={`${refinement.skill_name}-${refinement.attempt ?? index}-${index}`}
              refinement={refinement}
            />
          ))}
        </ol>
      </CardContent>
    </Card>
  )
}
