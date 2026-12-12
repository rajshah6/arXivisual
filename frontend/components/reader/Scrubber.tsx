"use client";

import { useRef, useState } from "react";
import { formatClock } from "@/lib/format";
import type { Stop } from "@/lib/section-model";

/**
 * The paper as one timeline: a segment per scene, as wide as the scene is
 * long, and a dot for each chapter that has nothing to play. Played scenes
 * fill in; the yellow playhead marks where you are.
 *
 * Every stop is a real button, so the timeline works from the keyboard:
 * Tab to a scene, Enter to play it, and on the current scene the arrow keys
 * step five seconds either way.
 */
export function Scrubber({
  stops,
  index,
  fraction,
  durations,
  smooth,
  onPick,
  onScrub,
  onStep,
}: {
  stops: Stop[];
  index: number;
  /** 0..1 through the current scene. */
  fraction: number;
  /** Seconds per video URL, for the ones measured so far. */
  durations: Record<string, number>;
  /** Ease the playhead between time updates (off while paused or dragging). */
  smooth: boolean;
  /** Jump to a stop. `at` is 0..1 through it when a pointer chose the spot. */
  onPick: (index: number, at: number) => void;
  /** Dragging within the current scene. */
  onScrub: (at: number) => void;
  /** Arrow keys on the current scene, in seconds. */
  onStep: (seconds: number) => void;
}) {
  const [dragging, setDragging] = useState(false);
  const dragRect = useRef<DOMRect | null>(null);

  // Segment widths follow scene length only once every scene is measured;
  // until then they are equal, so the bar re-proportions exactly once instead
  // of shuffling as each duration arrives.
  const scenes = stops.filter((s) => s.scene);
  const allMeasured = scenes.length > 0 && scenes.every((s) => durations[s.scene!.url] > 0);

  function positionIn(rect: DOMRect, clientX: number): number {
    if (rect.width <= 0) return 0;
    return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  }

  const ease = smooth && !dragging ? "260ms linear" : "0ms";

  return (
    <div role="group" aria-label="Scenes" className="timeline min-w-0 flex-1 touch-none select-none">
      {stops.map((stop, i) => {
        const current = i === index;
        const duration = stop.scene ? durations[stop.scene.url] : undefined;
        const name = stop.scene?.concept || stop.chapter.title;
        const label = `${stop.chapter.number}. ${name}${duration ? `, ${formatClock(duration)}` : ""}`;
        const tipSide = i < stops.length / 2 ? "left-0" : "right-0";
        const tip = (
          <span
            aria-hidden
            className={`pointer-events-none absolute bottom-full z-10 mb-1 hidden max-w-[min(70vw,360px)] truncate rounded-sm bg-white px-2 py-1 text-[13px] font-medium leading-tight text-black group-hover:block group-focus-visible:block ${tipSide}`}
          >
            {label}
          </span>
        );

        if (!stop.scene) {
          return (
            <button
              key={stop.key}
              type="button"
              aria-label={`${label}, no animation`}
              aria-current={current ? "true" : undefined}
              data-played={i < index}
              onClick={() => onPick(i, 0)}
              className="timeline-dot group"
            >
              {tip}
            </button>
          );
        }

        return (
          <button
            key={stop.key}
            type="button"
            aria-label={label}
            aria-current={current ? "true" : undefined}
            data-played={i < index}
            style={{ flexGrow: allMeasured && duration ? duration : 1 }}
            className="timeline-seg group"
            onClick={(e) => {
              // A drag on the current scene already scrubbed; do not also
              // treat its release as a click that restarts playback.
              if (current) return;
              // detail === 0 is a keyboard activation: start the scene.
              const at = e.detail === 0 ? 0 : positionIn(e.currentTarget.getBoundingClientRect(), e.clientX);
              onPick(i, at);
            }}
            onPointerDown={(e) => {
              if (!current || e.button !== 0) return;
              const rect = e.currentTarget.getBoundingClientRect();
              dragRect.current = rect;
              e.currentTarget.setPointerCapture(e.pointerId);
              setDragging(true);
              onScrub(positionIn(rect, e.clientX));
            }}
            onPointerMove={(e) => {
              if (!dragging || !current || !dragRect.current) return;
              onScrub(positionIn(dragRect.current, e.clientX));
            }}
            onPointerUp={() => setDragging(false)}
            onPointerCancel={() => setDragging(false)}
            onKeyDown={(e) => {
              if (!current) return;
              if (e.key === "ArrowLeft") {
                e.preventDefault();
                onStep(-5);
              } else if (e.key === "ArrowRight") {
                e.preventDefault();
                onStep(5);
              } else if (e.key === "Enter" || e.key === " ") {
                // The current scene's click is reserved for dragging; keys
                // restart it from the top like any other scene.
                e.preventDefault();
                onPick(i, 0);
              }
            }}
          >
            {current && (
              <>
                <span
                  className="timeline-fill"
                  style={{ width: `${fraction * 100}%`, transition: `width ${ease}` }}
                />
                <span
                  className="playhead"
                  style={{ left: `${fraction * 100}%`, transition: `left ${ease}` }}
                />
              </>
            )}
            {!dragging && tip}
          </button>
        );
      })}
    </div>
  );
}
