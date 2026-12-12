"use client";

import { useEffect } from "react";
import { reportError } from "@/lib/analytics";

/**
 * Last-resort boundary for failures in the root layout itself. Must render
 * its own <html>/<body>; keeps the background black so a crash never
 * flashes a white page.
 */
export default function GlobalError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    // instrumentation-client.ts runs before hydration, so the sink (if any)
    // is registered even though the root layout never mounted.
    reportError(error, { boundary: "global", digest: error.digest });
  }, [error]);

  // The root layout did not mount, so neither the stylesheet nor the web
  // fonts are available: everything is inline, on the same black ground.
  return (
    <html lang="en">
      <body style={{ margin: 0, background: "#000", color: "#ededed", fontFamily: "system-ui, sans-serif" }}>
        <div style={{ maxWidth: 640, padding: "96px 24px" }}>
          <h1 style={{ margin: 0, fontFamily: "Georgia, serif", fontSize: 44, fontWeight: 400, lineHeight: 1.05, color: "#fff" }}>
            arXivisual hit an error.
          </h1>
          <p style={{ margin: "20px 0 0", color: "#a3a3a3", fontSize: 16, lineHeight: 1.6 }}>{error.message}</p>
          <button
            type="button"
            onClick={reset}
            style={{ marginTop: 28, minHeight: 44, padding: "0 18px", borderRadius: 6, border: 0, background: "#fff", color: "#000", fontSize: 15, fontWeight: 600, cursor: "pointer" }}
          >
            Try again
          </button>
        </div>
      </body>
    </html>
  );
}
