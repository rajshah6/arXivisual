"use client";

import { useEffect, useSyncExternalStore } from "react";
import { motion } from "framer-motion";
import { setAnalyticsConsent } from "@/lib/analytics";
import {
  getStoredConsent,
  isClarityConfigured,
  setClarityConsent,
  type ConsentChoice,
} from "@/lib/clarity-consent";

/**
 * Cookie notice for PostHog (visitor counts) and, when configured, Microsoft
 * Clarity (session replays + heatmaps). Rendered by app/layout.tsx only when at
 * least one of them is on in this build.
 *
 * Clarity is not loaded at all until the visitor accepts (lib/clarity-consent
 * injects the tag from the Accept handler); Decline keeps it that way. Either
 * answer is remembered in localStorage and the bar stays hidden.
 * PostHog counts visits without cookies until the visitor accepts, and keeps
 * doing so after Decline (instrumentation-client.ts).
 *
 * Never blocks the page: a fixed card at the bottom (bottom-right from the
 * sm breakpoint so it does not cover the reader's processing pill), no
 * overlay, no focus trap. Visibility comes through useSyncExternalStore so the server renders
 * nothing (no hydration mismatch) and no state is set inside an effect.
 */

// Tiny external store: "has the visitor answered?" lives in localStorage.
const listeners = new Set<() => void>();
function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
function readOpen(): boolean {
  return getStoredConsent() === null;
}
function readServerOpen(): boolean {
  return false;
}

export function ConsentBar() {
  const open = useSyncExternalStore(subscribe, readOpen, readServerOpen);

  // While the bar is up, <html data-consent-open> lets other fixed bottom
  // elements move out of its way (globals.css lifts the reader's processing
  // pill on small screens; on wider screens the bar sits bottom-right and the
  // centred pill is not covered).
  useEffect(() => {
    if (!open) return;
    document.documentElement.setAttribute("data-consent-open", "");
    return () => document.documentElement.removeAttribute("data-consent-open");
  }, [open]);

  if (!open) return null;

  function choose(choice: ConsentChoice) {
    setClarityConsent(choice);
    setAnalyticsConsent(choice === "granted");
    listeners.forEach((listener) => listener());
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.4, delay: 0.8, ease: "easeOut" }}
      role="region"
      aria-label="Cookie notice"
      className="pointer-events-none fixed inset-x-0 bottom-0 z-50 flex justify-center px-4 pb-4 sm:justify-end sm:pb-6 sm:pr-6"
    >
      <div className="pointer-events-auto flex w-full max-w-2xl flex-col gap-3 sm:max-w-md rounded-2xl border border-white/[0.08] bg-black/70 p-4 shadow-lg shadow-black/30 backdrop-blur-xl sm:flex-row sm:items-center sm:gap-5 sm:px-5">
        <p className="text-sm leading-relaxed text-white/50">
          {isClarityConfigured() ? (
            <>
              We&apos;d like to use cookies to recognise return visits, and
              Microsoft Clarity to see how the site is used (session replays,
              heatmaps). Both start only if you accept.{" "}
              <a
                href="https://learn.microsoft.com/clarity/setup-and-installation/clarity-cookies"
                target="_blank"
                rel="noopener noreferrer"
                className="text-white/70 underline decoration-white/20 underline-offset-4 transition-colors hover:text-white"
              >
                What Clarity stores
              </a>
            </>
          ) : (
            <>Can we use cookies to recognise return visits? No ads.</>
          )}
        </p>
        <div className="flex shrink-0 gap-2">
          <button
            type="button"
            onClick={() => choose("denied")}
            className="rounded-full border border-white/[0.08] px-4 py-2 text-sm text-white/50 transition-colors hover:bg-white/[0.06] hover:text-white/80"
          >
            Decline
          </button>
          <button
            type="button"
            onClick={() => choose("granted")}
            className="rounded-full border border-white/[0.15] bg-white/[0.10] px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-white/[0.16]"
          >
            Accept
          </button>
        </div>
      </div>
    </motion.div>
  );
}
