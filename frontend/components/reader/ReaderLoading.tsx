"use client";

import { useParams } from "next/navigation";
import { LoadingLine } from "@/components/LoadingLine";
import { isArxivId } from "@/lib/arxiv-id";

/**
 * The reader before its paper has arrived: a title card that only knows the
 * paper's number, and a playhead running the empty timeline. Laid out on the
 * reader's own grid so that when the paper arrives the title replaces the
 * number and the scrubber replaces the line, in place, and nothing jumps.
 */
export function ReaderLoading({ arxivId, label = "Loading paper" }: { arxivId?: string; label?: string }) {
  // The route-level fallback renders before the page has its params.
  const params = useParams<{ id?: string[] }>();
  const fromRoute = params?.id?.map((part) => decodeURIComponent(part)).join("/");
  const id = arxivId || fromRoute || "";

  return (
    <div>
      <div className="shell pb-5 pt-1 sm:pt-3" aria-hidden>
        <div className="h-[58px]" />
      </div>
      <div className="stage-wrap" aria-hidden>
        <div className="stage grid place-items-center text-center">
          {isArxivId(id) && (
            <p className="fade-in">
              <span className="block text-[13px] text-quiet sm:text-[15px]">arXiv</span>
              <span className="display mt-2 block text-[clamp(22px,4.4vw,58px)] sm:mt-3">{id}</span>
            </p>
          )}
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
