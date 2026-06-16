import type { HTMLAttributes, ReactNode } from "react"
import JsonView from "@uiw/react-json-view"

// react-json-view renders string values in a <span> with default (collapsing)
// whitespace, so multiline strings — most notably skill-library `code` — show up
// as one run-on line. We override the String value renderer so that any string
// containing newlines is shown verbatim (preserved whitespace, monospace, on its
// own line). Single-line strings fall through to the library's default rendering.
function renderString(
  props: HTMLAttributes<HTMLSpanElement>,
  result: { type: "type" | "value"; value?: unknown },
): ReactNode {
  if (
    result.type === "value" &&
    typeof result.value === "string" &&
    result.value.includes("\n")
  ) {
    return (
      <span
        {...props}
        style={{
          ...props.style,
          display: "block",
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
          fontFamily:
            "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
        }}
      />
    )
  }
  return undefined
}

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
    >
      <JsonView.String render={renderString} />
    </JsonView>
  )
}
