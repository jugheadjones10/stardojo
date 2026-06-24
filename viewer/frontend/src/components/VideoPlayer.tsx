import type { Step } from "@/lib/api"

export function VideoPlayer({ step }: { step: Step }) {
  if (!step.video) {
    if (step.state !== "active") return null

    return (
      <div className="border-b p-4">
        <div className="mx-auto grid aspect-video max-h-[52vh] w-full place-items-center rounded-lg border bg-muted text-sm text-muted-foreground">
          Step video is recording
        </div>
      </div>
    )
  }

  return (
    <div className="border-b p-4">
      <video
        src={step.video.clip_url} // already "/api/runs/{id}/video/{clip}"
        controls
        className="mx-auto max-h-[52vh] w-full rounded-lg border bg-black object-contain"
      />
    </div>
  )
}
