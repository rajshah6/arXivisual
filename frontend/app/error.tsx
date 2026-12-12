"use client";

import { useEffect } from "react";
import { CrashScreen } from "@/components/CrashScreen";
import { reportError } from "@/lib/analytics";

/**
 * Route-level error boundary for every page under the root layout. Without
 * one, a render-phase throw unmounts the whole tree to Next's white
 * "Application error" screen with nothing to act on.
 */
export default function RootError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Page crashed:", error);
    // The boundary caught it, so window.onerror never fires — forward it.
    // No-op unless PostHog is initialised.
    reportError(error, { boundary: "route", digest: error.digest });
  }, [error]);

  return <CrashScreen body="Trying again usually fixes it." error={error} reset={reset} />;
}
