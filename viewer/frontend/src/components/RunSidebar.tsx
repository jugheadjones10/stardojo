import { PanelLeft, Sprout } from "lucide-react"
import pufferchick from "@/assets/pufferchick.png"
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarMenuSkeleton,
  SidebarRail,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar"
import { StatusIcon } from "@/components/StatusBadge"
import { ViewSwitch, type View } from "@/components/ViewSwitch"
import { useRuns } from "@/lib/api"

// Brand glyph that doubles as the expand affordance while collapsed: like ChatGPT,
// hovering the app icon in icon-mode swaps it for a "open sidebar" icon.
function BrandToggle() {
  const { toggleSidebar } = useSidebar()
  return (
    <button
      type="button"
      onClick={toggleSidebar}
      aria-label="Toggle runs sidebar"
      title="Toggle sidebar"
      className="group/brand flex size-7 shrink-0 items-center justify-center rounded-md outline-hidden hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-sidebar-ring"
    >
      <img
        src={pufferchick}
        alt="Stalley"
        className="size-5 [image-rendering:pixelated] group-data-[collapsible=icon]:group-hover/brand:hidden"
      />
      <PanelLeft className="hidden size-5 text-sidebar-foreground group-data-[collapsible=icon]:group-hover/brand:block" />
    </button>
  )
}

export function RunSidebar({
  selectedRun,
  onSelect,
  view = "runs",
  onViewChange,
}: {
  selectedRun: string | null
  onSelect: (run: string) => void
  view?: View
  onViewChange?: (v: View) => void
}) {
  const { data: runs, isLoading, error } = useRuns()

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <div className="flex items-center gap-1 px-0.5 py-1">
          <BrandToggle />
          <span className="font-semibold group-data-[collapsible=icon]:hidden">
            Stalley Runs
          </span>
          <SidebarTrigger className="ml-auto group-data-[collapsible=icon]:hidden" />
        </div>
        {onViewChange && <ViewSwitch view={view} onChange={onViewChange} />}
      </SidebarHeader>

      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Runs</SidebarGroupLabel>
          <SidebarMenu>
            {isLoading &&
              [0, 1, 2].map((i) => (
                <SidebarMenuItem key={i}>
                  <SidebarMenuSkeleton showIcon />
                </SidebarMenuItem>
              ))}

            {error && (
              <p className="px-2 py-1 text-xs text-destructive group-data-[collapsible=icon]:hidden">
                Failed to load runs.
              </p>
            )}

            {runs?.length === 0 && (
              <p className="px-2 py-1 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
                No runs found.
              </p>
            )}

            {runs?.map((run) => (
              <SidebarMenuItem key={run.id}>
                <SidebarMenuButton
                  tooltip={`${run.task} · ${run.status}`}
                  isActive={run.id === selectedRun}
                  onClick={() => onSelect(run.id)}
                >
                  <Sprout />
                  <span className="truncate">{run.task}</span>
                  <StatusIcon
                    status={run.status}
                    className="ml-auto shrink-0 group-data-[collapsible=icon]:hidden"
                  />
                </SidebarMenuButton>
              </SidebarMenuItem>
            ))}
          </SidebarMenu>
        </SidebarGroup>
      </SidebarContent>

      <SidebarRail />
    </Sidebar>
  )
}
