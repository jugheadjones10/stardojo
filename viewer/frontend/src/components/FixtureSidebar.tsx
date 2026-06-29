import goat from "@/assets/goat.png"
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
} from "@/components/ui/sidebar"
import { ViewSwitch, type View } from "@/components/ViewSwitch"
import { useFixtures } from "@/lib/api"

export function FixtureSidebar({
  selectedFixture,
  onSelect,
  view,
  onViewChange,
}: {
  selectedFixture: string | null
  onSelect: (id: string) => void
  view: View
  onViewChange: (v: View) => void
}) {
  const { data: fixtures, isLoading, error } = useFixtures()

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader>
        <div className="flex items-center gap-1 px-0.5 py-1">
          <img
            src={goat}
            alt=""
            className="size-5 shrink-0 [image-rendering:pixelated]"
          />
          <span className="font-semibold group-data-[collapsible=icon]:hidden">
            Fixtures
          </span>
        </div>
        <ViewSwitch view={view} onChange={onViewChange} />
      </SidebarHeader>

      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupLabel>Fixtures</SidebarGroupLabel>
          <SidebarMenu>
            {isLoading &&
              [0, 1, 2].map((i) => (
                <SidebarMenuItem key={i}>
                  <SidebarMenuSkeleton showIcon />
                </SidebarMenuItem>
              ))}

            {error && (
              <p className="px-2 py-1 text-xs text-destructive group-data-[collapsible=icon]:hidden">
                Failed to load fixtures.
              </p>
            )}

            {fixtures?.length === 0 && (
              <p className="px-2 py-1 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden">
                No fixtures yet. Use "Save as fixture" on a step.
              </p>
            )}

            {fixtures?.map((fx) => (
              <SidebarMenuItem key={fx.id}>
                <SidebarMenuButton
                  tooltip={`${fx.name} · ${fx.num_trials} trials`}
                  isActive={fx.id === selectedFixture}
                  onClick={() => onSelect(fx.id)}
                >
                  <img
                    src={goat}
                    alt=""
                    className="size-4 shrink-0 [image-rendering:pixelated]"
                  />
                  <span className="truncate">{fx.name}</span>
                  <span className="ml-auto shrink-0 text-xs tabular-nums text-muted-foreground group-data-[collapsible=icon]:hidden">
                    {fx.num_trials}
                  </span>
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
