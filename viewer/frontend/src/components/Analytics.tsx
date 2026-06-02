import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Progress } from "@/components/ui/progress"
import { fmtCost, fmtPct } from "@/lib/format"
import type { Manifest, Step } from "@/lib/api"

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-lg font-semibold tabular-nums">{value}</div>
    </div>
  )
}

export function Analytics({ manifest, step }: { manifest: Manifest; step: Step }) {
  const trend = manifest.steps.map((s) => ({
    step: s.step_num,
    tokens: s.tokens.total ?? 0,
    cost: Number(((s.cost_usd ?? 0) * 1000).toFixed(3)), // milli-USD for a readable axis
  }))

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">
            Context window
            <span className="ml-2 font-normal text-muted-foreground">
              {fmtPct(step.context_window)}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Progress value={(step.context_window ?? 0) * 100} />
          <p className="mt-2 text-xs text-muted-foreground">
            {step.tokens.prompt?.toLocaleString() ?? "—"} prompt tokens of the
            model's window.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">This step</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <Metric label="Cost" value={fmtCost(step.cost_usd)} />
            <Metric label="Prompt" value={step.tokens.prompt?.toLocaleString() ?? "—"} />
            <Metric
              label="Completion"
              value={step.tokens.completion?.toLocaleString() ?? "—"}
            />
            <Metric label="Total" value={step.tokens.total?.toLocaleString() ?? "—"} />
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Tokens per step</CardTitle>
        </CardHeader>
        <CardContent>
          <div className="h-56">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={trend} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-border" />
                <XAxis
                  dataKey="step"
                  tickLine={false}
                  axisLine={false}
                  className="text-xs"
                />
                <YAxis tickLine={false} axisLine={false} width={48} className="text-xs" />
                <Tooltip
                  contentStyle={{
                    background: "var(--popover)",
                    border: "1px solid var(--border)",
                    borderRadius: "var(--radius)",
                    fontSize: 12,
                  }}
                />
                <Line
                  type="monotone"
                  dataKey="tokens"
                  stroke="var(--chart-1)"
                  strokeWidth={2}
                  dot={{ r: 2 }}
                  activeDot={{ r: 4 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </CardContent>
      </Card>
    </div>
  )
}
