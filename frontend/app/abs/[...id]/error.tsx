"use client";

import { useEffect } from "react";
import { CrashScreen } from "@/components/CrashScreen";
import { reportError } from "@/lib/analytics";

/**
 * Route-level error boundary for the paper page. Without one, an uncaught
 * render error unmounts the whole tree to a blank page with nothing to act
 * on; this keeps the crash visible, logged, and recoverable.
 */
export default function PaperPageError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("Paper page crashed:", error);
    // This boundary is nested inside app/error.tsx, so the crash never
    // bubbles to the one that reports — forward it from here too. No-op
    // unless PostHog is initialised.
    reportError(error, { boundary: "paper", digest: error.digest });
  }, [error]);

  return <CrashScreen body="The paper is safe. Trying again usually fixes it." error={error} reset={reset} />;
}
