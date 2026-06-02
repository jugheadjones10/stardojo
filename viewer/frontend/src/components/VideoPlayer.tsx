import { useRef, useState } from "react"
import { Play, Repeat } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { Step } from "@/lib/api"

export function VideoPlayer({ step }: { step: Step }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [active, setActive] = useState<number | null>(null)
  const [loop, setLoop] = useState(false)
  const windowRef = useRef<{ start: number; end: number } | null>(null)

  if (!step.video) return null

  const seekTo = (a: Step["actions"][number]) => {
    if (!a.video || !videoRef.current) return
    windowRef.current = { start: a.video.start_s, end: a.video.end_s }
    setActive(a.index)
    videoRef.current.currentTime = a.video.start_s
    void videoRef.current.play()
  }

  const onTimeUpdate = () => {
    const v = videoRef.current
    if (!v) return
    const t = v.currentTime
    // Stop/loop at the end of the active action's window.
    const w = windowRef.current
    if (w && t >= w.end) {
      if (loop) v.currentTime = w.start
      else {
        v.pause()
        windowRef.current = null
      }
    }
    // Highlight whichever action window currently contains the playhead.
    const hit = step.actions.find(
      (a) => a.video && t >= a.video.start_s && t < a.video.end_s,
    )
    setActive(hit?.index ?? null)
  }

  const seekable = step.actions.some((a) => a.video)

  return (
    <div className="flex flex-col gap-3 border-b p-4">
      <video
        ref={videoRef}
        src={step.video.clip_url} // already "/api/runs/{id}/video/{clip}"
        controls
        onTimeUpdate={onTimeUpdate}
        className="mx-auto max-h-[52vh] w-full rounded-lg border bg-black object-contain"
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          variant={loop ? "default" : "outline"}
          onClick={() => setLoop((l) => !l)}
          aria-pressed={loop}
        >
          <Repeat className="size-3.5" />
          Loop
        </Button>
        <Separator />
        {step.actions.map((a) => (
          <button
            key={a.index}
            type="button"
            onClick={() => seekTo(a)}
            disabled={!a.video}
            title={a.video ? "Seek to this action" : "No per-action timing for this run"}
          >
            <Badge
              variant={active === a.index ? "default" : "secondary"}
              className={a.video ? "cursor-pointer gap-1" : "gap-1 opacity-50"}
            >
              {a.video && <Play className="size-3" />}
              {a.skill_name ?? a.text}
            </Badge>
          </button>
        ))}
        {!seekable && (
          <span className="text-xs text-muted-foreground">
            per-action seek unavailable for this run
          </span>
        )}
      </div>
    </div>
  )
}

function Separator() {
  return <span className="mx-1 h-4 w-px bg-border" aria-hidden />
}
