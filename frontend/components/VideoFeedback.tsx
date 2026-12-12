"use client";

import { useState, useSyncExternalStore } from "react";
import { sendVideoFeedback } from "@/lib/api";

const DOWN_REASONS = [
  "Overlapping text",
  "Elements cut off",
  "Audio issue",
  "Wrong concept",
];

type Stage = "vote" | "reason" | "done";

/**
 * Yes/No verdict on one rendered visualization. Every vote is labeled ground
 * truth for the backend's visual-QA loop, so keep friction minimal: one tap
 * for Yes, one tap + optional reason for No. A localStorage guard keeps
 * repeat votes from the same browser out of the dataset.
 */
export function VideoFeedback({ vizId }: { vizId: string }) {
  const storageKey = `arxivisual-fb-${vizId}`;
  const [stage, setStage] = useState<Stage>("vote");
  const [thanked, setThanked] = useState(false);
  // SSR renders the buttons (server snapshot false); after hydration the
  // client snapshot hides them if this browser already voted. localStorage
  // never changes behind our back, so subscribe is a no-op.
  const alreadyVoted = useSyncExternalStore(
    () => () => {},
    () => {
      try {
        return localStorage.getItem(storageKey) !== null;
      } catch {
        return false; // storage unavailable — backend rate limit caps abuse
      }
    },
    () => false
  );

  function submitVote(v: "up" | "down", reason?: string) {
    // Exactly ONE row per user action: a bare No only opens the reason stage,
    // and the POST fires when that stage resolves (reason or Skip). Sending on
    // the initial No too would double-count downvotes in the labeled dataset.
    // Fire-and-forget: a lost vote is not worth interrupting reading for.
    sendVideoFeedback(vizId, v, reason).catch(() => {});
    try {
      localStorage.setItem(storageKey, "1");
    } catch {
      // Storage unavailable (private mode) — the vote still counted.
    }
    setThanked(true);
    setStage("done");
  }

  if (alreadyVoted && stage === "vote") return null;

  if (stage === "done") {
    return thanked ? (
      <p role="status" className="text-[15px] text-quiet">
        Thanks. This helps improve future renders.
      </p>
    ) : null;
  }

  if (stage === "reason") {
    return (
      <div className="flex flex-wrap items-center gap-x-2 gap-y-2 text-[15px]">
        <span className="mr-1 text-quiet">What went wrong?</span>
        {DOWN_REASONS.map((r) => (
          <button
            key={r}
            type="button"
            onClick={() => submitVote("down", r)}
            className="btn btn-secondary btn-small"
          >
            {r}
          </button>
        ))}
        <button
          type="button"
          onClick={() => submitVote("down")}
          className="nav-link ml-1 cursor-pointer"
        >
          Skip
        </button>
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-2 text-[15px]">
      <span className="mr-1 text-quiet">Was this animation helpful?</span>
      <button type="button" onClick={() => submitVote("up")} className="btn btn-secondary btn-small">
        Yes
      </button>
      <button type="button" onClick={() => setStage("reason")} className="btn btn-secondary btn-small">
        No
      </button>
    </div>
  );
}
