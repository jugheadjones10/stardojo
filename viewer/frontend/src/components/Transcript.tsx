// Renders LLM chat messages as a readable transcript. Each message's text parts
// are shown with their original whitespace/newlines preserved (the prompt already
// contains structure like "Current task:\n...", "Inventory [...]"), which the JSON
// tree view flattens into an unreadable escaped string. Embedded JSON spans (e.g.
// the "Valid action set" array) are detected and rendered as proper JSON blocks.

import { useState } from "react"
import { ChevronsDownUp, ChevronsUpDown } from "lucide-react"
import { Button } from "@/components/ui/button"
import { JsonTree } from "@/components/JsonTree"

// A JSON block with a toggle to expand-all / collapse. Remounts JsonTree (via key)
// because @uiw/react-json-view only reads `collapsed` on mount.
function JsonBlock({ value }: { value: unknown }) {
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="relative rounded-md border bg-muted/40">
      <Button
        variant="ghost"
        size="icon"
        className="absolute top-1 right-1 z-10 size-6"
        title={expanded ? "Collapse" : "Expand all"}
        aria-label={expanded ? "Collapse JSON" : "Expand JSON fully"}
        aria-pressed={expanded}
        onClick={() => setExpanded((v) => !v)}
      >
        {expanded ? (
          <ChevronsDownUp className="size-3.5" />
        ) : (
          <ChevronsUpDown className="size-3.5" />
        )}
      </Button>
      <div className="overflow-auto p-2 pr-9">
        <JsonTree
          key={expanded ? "expanded" : "collapsed"}
          data={value}
          collapsed={expanded ? false : 1}
        />
      </div>
    </div>
  )
}

function partText(part: unknown): string | null {
  if (typeof part === "string") return part
  if (part && typeof part === "object") {
    const p = part as Record<string, unknown>
    if (p.type === "text" && typeof p.text === "string") return p.text
  }
  return null
}

type Segment = { kind: "text"; value: string } | { kind: "json"; value: unknown }

// Find the index of the bracket that closes the one at `start`, respecting strings.
function matchingBracketEnd(s: string, start: number): number {
  const close = s[start] === "[" ? "]" : "}"
  void close
  let depth = 0
  let inStr = false
  let esc = false
  for (let i = start; i < s.length; i++) {
    const ch = s[i]
    if (inStr) {
      if (esc) esc = false
      else if (ch === "\\") esc = true
      else if (ch === '"') inStr = false
      continue
    }
    if (ch === '"') inStr = true
    else if (ch === "[" || ch === "{") depth++
    else if (ch === "]" || ch === "}") {
      depth--
      if (depth === 0) return i
    }
  }
  return -1
}

const MIN_JSON_LEN = 40

// Worth pulling out as a JSON block? Skip short spans and pure-number arrays
// (e.g. coordinates like [-3, -3]) so prose stays intact.
function isRenderableJson(value: unknown, raw: string): boolean {
  if (raw.length < MIN_JSON_LEN) return false
  if (Array.isArray(value)) {
    if (value.length === 0) return false
    return !value.every((x) => typeof x === "number")
  }
  return !!value && typeof value === "object" && Object.keys(value).length > 0
}

// Split a text blob into prose and embedded-JSON segments.
function splitSegments(text: string): Segment[] {
  const segs: Segment[] = []
  let i = 0
  let textStart = 0
  while (i < text.length) {
    const ch = text[i]
    if (ch === "[" || ch === "{") {
      const end = matchingBracketEnd(text, i)
      if (end !== -1) {
        const raw = text.slice(i, end + 1)
        let parsed: unknown
        try {
          parsed = JSON.parse(raw)
        } catch {
          parsed = undefined
        }
        if (parsed !== undefined && isRenderableJson(parsed, raw)) {
          if (i > textStart) segs.push({ kind: "text", value: text.slice(textStart, i) })
          segs.push({ kind: "json", value: parsed })
          i = end + 1
          textStart = i
          continue
        }
      }
    }
    i++
  }
  if (textStart < text.length) segs.push({ kind: "text", value: text.slice(textStart) })
  return segs
}

function TextPart({ text }: { text: string }) {
  const segs = splitSegments(text)
  return (
    <div className="space-y-2">
      {segs.map((seg, i) =>
        seg.kind === "json" ? (
          <JsonBlock key={i} value={seg.value} />
        ) : seg.value.trim() === "" ? null : (
          <p key={i} className="text-sm leading-relaxed whitespace-pre-wrap break-words">
            {seg.value.trim()}
          </p>
        ),
      )}
    </div>
  )
}

const ROLE_TONE: Record<string, string> = {
  system: "text-amber-600",
  user: "text-sky-600",
  assistant: "text-emerald-600",
  tool: "text-violet-600",
}

export function Transcript({ messages }: { messages: unknown[] }) {
  return (
    <div className="space-y-4">
      {messages.map((m, i) => {
        const msg = (m ?? {}) as Record<string, unknown>
        const role = typeof msg.role === "string" ? msg.role : "message"
        const content = msg.content
        const parts = Array.isArray(content) ? content : [content]

        return (
          <div key={i} className="overflow-hidden rounded-lg border">
            <div
              className={`border-b bg-muted/40 px-3 py-1.5 text-xs font-semibold tracking-wide uppercase ${
                ROLE_TONE[role] ?? "text-muted-foreground"
              }`}
            >
              {role}
            </div>
            <div className="space-y-3 p-3">
              {parts.map((part, j) => {
                const text = partText(part)
                if (text !== null) {
                  return <TextPart key={j} text={text} />
                }
                // Non-text part (e.g. an image_url payload) — show its raw JSON.
                return (
                  <pre
                    key={j}
                    className="overflow-auto rounded bg-muted p-2 text-xs"
                  >
                    {JSON.stringify(part, null, 2)}
                  </pre>
                )
              })}
            </div>
          </div>
        )
      })}
    </div>
  )
}
