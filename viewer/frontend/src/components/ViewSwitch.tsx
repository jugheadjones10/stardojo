import { cn } from "@/lib/utils"

export type View = "runs" | "fixtures"

// Small segmented control to switch the top-level view between Runs and Fixtures.
export function ViewSwitch({
  view,
  onChange,
}: {
  view: View
  onChange: (v: View) => void
}) {
  return (
    <div className="flex rounded-md border p-0.5 text-xs group-data-[collapsible=icon]:hidden">
      {(["runs", "fixtures"] as const).map((v) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          className={cn(
            "flex-1 rounded px-2 py-1 capitalize outline-hidden transition-colors",
            view === v
              ? "bg-sidebar-accent font-semibold text-sidebar-accent-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {v}
        </button>
      ))}
    </div>
  )
}
