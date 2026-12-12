"use client";

import { useId, useState } from "react";
import { sendSiteFeedback } from "@/lib/api";

/**
 * "Send feedback" in the footer of every page: one link until someone opens
 * it, then a small form in place. Comments go to the same feedback endpoint
 * as before and are read as feature requests.
 */
export function SiteFeedback() {
  const fieldId = useId();
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = comment.trim();
    if (!trimmed || state === "sending") return;
    setState("sending");
    try {
      await sendSiteFeedback(trimmed.slice(0, 2000));
      setState("sent");
    } catch {
      setState("error");
    }
  }

  if (state === "sent") {
    return (
      <p role="status" className="shrink-0 text-ink">
        Feedback sent. Thank you.
      </p>
    );
  }

  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} className="link shrink-0 cursor-pointer text-left">
        Send feedback
      </button>
    );
  }

  return (
    <form onSubmit={submit} className="w-full sm:max-w-sm">
      <label htmlFor={fieldId} className="block text-ink">
        What should arXivisual do better?
      </label>
      <textarea
        id={fieldId}
        value={comment}
        onChange={(e) => setComment(e.target.value)}
        rows={3}
        maxLength={2000}
        autoFocus
        placeholder="A missing feature, a paper it handled badly, anything."
        className="field mt-2"
      />
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <button
          type="submit"
          disabled={!comment.trim() || state === "sending"}
          className="btn btn-primary btn-small"
        >
          {state === "sending" ? "Sending" : "Send feedback"}
        </button>
        <button type="button" onClick={() => setOpen(false)} className="nav-link cursor-pointer">
          Cancel
        </button>
        {state === "error" && (
          <span role="alert" className="text-red">
            That didn&apos;t send. Try again in a moment.
          </span>
        )}
      </div>
    </form>
  );
}
