import type { ComponentType } from "react"
import {
  CheckCircle2,
  CircleSlash,
  Loader2,
  TriangleAlert,
  XCircle,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { cn } from "@/lib/utils"

type Variant = "default" | "secondary" | "destructive" | "outline"

const MAP: Record<
  string,
  { label: string; Icon: ComponentType<{ className?: string }>; variant: Variant; spin?: boolean; tone?: string }
> = {
  running: { label: "live", Icon: Loader2, variant: "default", spin: true },
  completed: { label: "completed", Icon: CheckCircle2, variant: "secondary", tone: "text-emerald-600" },
  truncated: { label: "truncated", Icon: TriangleAlert, variant: "secondary", tone: "text-amber-600" },
  error: { label: "error", Icon: XCircle, variant: "destructive" },
  interrupted: { label: "interrupted", Icon: CircleSlash, variant: "outline", tone: "text-muted-foreground" },
}

// Status is conveyed by icon + label (never color alone) for accessibility.
export function StatusBadge({ status, className }: { status: string; className?: string }) {
  const s = MAP[status] ?? { label: status, Icon: CircleSlash, variant: "outline" as Variant }
  return (
    <Badge variant={s.variant} className={cn("gap-1", className)}>
      <s.Icon className={cn("size-3", s.spin && "animate-spin", s.tone)} />
      {s.label}
    </Badge>
  )
}

// Icon-only variant for tight spots (e.g. a collapsed run row). Pair with a label/tooltip.
export function StatusIcon({ status, className }: { status: string; className?: string }) {
  const s = MAP[status] ?? { label: status, Icon: CircleSlash, variant: "outline" as Variant }
  return (
    <s.Icon
      aria-label={s.label}
      className={cn("size-3.5", s.spin && "animate-spin", s.tone ?? "text-muted-foreground", className)}
    />
  )
}
