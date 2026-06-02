import JsonView from "@uiw/react-json-view"

export function JsonTree({
  data,
  collapsed = false,
}: {
  data: unknown
  collapsed?: number | boolean
}) {
  return (
    <JsonView
      value={data as object}
      collapsed={collapsed}
      shortenTextAfterLength={0} // 0 = never truncate; show full string values
      className="text-xs"
    />
  )
}
