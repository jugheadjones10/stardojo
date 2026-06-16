import type { Step } from "@/lib/api"

export function VideoPlayer({ step }: { step: Step }) {
  if (!step.video) return null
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
