import { LoadingLine } from "@/components/LoadingLine";
import { PaperScene } from "@/components/reader/PaperScene";

/**
 * The reader before its paper has arrived: the page of a paper being written
 * out and read on the stage, and a playhead running the empty timeline. Laid
 * out on the reader's own grid so that when the paper arrives the stage and
 * the scrubber are already where they will stay, and nothing jumps.
 */
export function ReaderLoading({ label = "Loading paper" }: { label?: string }) {
  return (
    <div>
      <div className="shell pb-5 pt-1 sm:pt-3" aria-hidden>
        <div className="h-[58px]" />
      </div>
      <div className="stage-wrap">
        <div className="stage">
          <PaperScene phase="reading" />
        </div>
      </div>
      <div className="shell mt-3 sm:mt-4">
        <div className="flex items-start gap-3 sm:gap-4">
          <span aria-hidden className="h-12 w-12 flex-none rounded-full border border-track" />
          <LoadingLine label={label} className="min-w-0 flex-1 pt-2.5" />
        </div>
      </div>
    </div>
  );
}
