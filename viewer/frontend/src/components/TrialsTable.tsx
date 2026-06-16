import { useMemo, useState } from "react"
import { ArrowDown, ArrowUp, ChevronsUpDown } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"
import { fmtCost, fmtInt, fmtLatency } from "@/lib/format"
import type { TrialSummary } from "@/lib/api"

type SortKey = keyof Pick<
  TrialSummary,
  "model" | "prompt_version" | "status" | "tokens" | "cost_usd" | "latency_ms" | "program_name" | "created_at"
>

const COLUMNS: { key: SortKey; label: string; numeric?: boolean }[] = [
  { key: "model", label: "Model" },
  { key: "prompt_version", label: "Prompt" },
  { key: "status", label: "Status" },
  { key: "tokens", label: "Tokens", numeric: true },
  { key: "cost_usd", label: "Cost", numeric: true },
  { key: "latency_ms", label: "Latency", numeric: true },
  { key: "program_name", label: "Program" },
]

function cell(t: TrialSummary, key: SortKey) {
  switch (key) {
    case "status":
      return (
        <Badge variant={t.status === "error" ? "destructive" : "secondary"}>{t.status}</Badge>
      )
    case "tokens":
      return <span className="tabular-nums">{fmtInt(t.tokens)}</span>
    case "cost_usd":
      return <span className="tabular-nums">{fmtCost(t.cost_usd)}</span>
    case "latency_ms":
      return <span className="tabular-nums">{fmtLatency(t.latency_ms)}</span>
    case "program_name":
      return <span className="font-mono text-xs">{t.program_name ?? "—"}</span>
    default:
      return <span>{(t[key] as string) ?? "—"}</span>
  }
}

export function TrialsTable({
  trials,
  selectedTrial,
  onSelect,
}: {
  trials: TrialSummary[]
  selectedTrial: string | null
  onSelect: (trialId: string) => void
}) {
  const [sortKey, setSortKey] = useState<SortKey>("created_at")
  const [asc, setAsc] = useState(true)

  const sorted = useMemo(() => {
    const rows = [...trials]
    rows.sort((a, b) => {
      const av = a[sortKey] as number | string | null
      const bv = b[sortKey] as number | string | null
      if (av == null) return 1
      if (bv == null) return -1
      const cmp = typeof av === "number" && typeof bv === "number"
        ? av - bv
        : String(av).localeCompare(String(bv))
      return asc ? cmp : -cmp
    })
    return rows
  }, [trials, sortKey, asc])

  function toggleSort(key: SortKey) {
    if (key === sortKey) setAsc((p) => !p)
    else {
      setSortKey(key)
      setAsc(true)
    }
  }

  if (trials.length === 0) {
    return (
      <p className="p-6 text-center text-sm text-muted-foreground">
        No trials yet. Run <code className="font-mono">cli/run_fixture_eval.py</code> against this
        fixture.
      </p>
    )
  }

  return (
    <div className="overflow-x-auto rounded-md border">
      <table className="w-full text-sm">
        <thead className="border-b bg-muted/40 text-xs text-muted-foreground">
          <tr>
            {COLUMNS.map((c) => (
              <th key={c.key} className={cn("px-3 py-2", c.numeric ? "text-right" : "text-left")}>
                <button
                  type="button"
                  onClick={() => toggleSort(c.key)}
                  className={cn(
                    "inline-flex items-center gap-1 hover:text-foreground",
                    c.numeric && "flex-row-reverse",
                  )}
                >
                  {c.label}
                  {sortKey === c.key ? (
                    asc ? <ArrowUp className="size-3" /> : <ArrowDown className="size-3" />
                  ) : (
                    <ChevronsUpDown className="size-3 opacity-40" />
                  )}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sorted.map((t) => (
            <tr
              key={t.trial_id}
              onClick={() => onSelect(t.trial_id)}
              className={cn(
                "cursor-pointer border-b last:border-0 hover:bg-muted/40",
                t.trial_id === selectedTrial && "bg-muted/60",
              )}
            >
              {COLUMNS.map((c) => (
                <td key={c.key} className={cn("px-3 py-2", c.numeric && "text-right")}>
                  {cell(t, c.key)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
