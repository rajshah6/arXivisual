/**
 * Next.js client instrumentation hook (`instrumentation-client.ts` at the app
 * root): runs once in the browser, before the app hydrates. App Router
 * navigations do not re-run it.
 *
 * Everything here is opt-in through NEXT_PUBLIC_* build args. With neither
 * variable set — local dev, CI, an image built without the args — nothing
 * initialises and no analytics request is ever made.
 */
import posthog from "posthog-js";
import { registerAnalytics, registerAnalyticsConsent } from "@/lib/analytics";
import { CLARITY_PROJECT_ID, applyStoredClarityConsent } from "@/lib/clarity-consent";

const POSTHOG_KEY = process.env.NEXT_PUBLIC_POSTHOG_KEY;
// NEXT_PUBLIC_POSTHOG_HOST is the UI/app host (https://us.posthog.com or
// https://eu.posthog.com). PostHog's own docs use the same variable name for
// the INGEST host (https://us.i.posthog.com); accept that spelling too by
// dropping the ".i" segment, since capture always goes through /ingest here.
const POSTHOG_UI_HOST = (process.env.NEXT_PUBLIC_POSTHOG_HOST || "https://us.posthog.com")
  .replace(".i.posthog.com", ".posthog.com")
  .replace(/\/+$/, "");

if (POSTHOG_KEY) {
  posthog.init(POSTHOG_KEY, {
    // Same-origin reverse proxy (rewrites in next.config.ts) so capture
    // traffic is first-party; ui_host keeps toolbar/app links pointing at
    // the real PostHog UI.
    api_host: "/ingest",
    ui_host: POSTHOG_UI_HOST,
    // Dated defaults (value from the PostHog Next.js docs): pageviews fire on
    // History API changes, so App Router navigations count exactly once —
    // no manual pageview hook.
    defaults: "2026-05-30",
    // Cookies only for visitors who accept them in components/ConsentBar.tsx,
    // so a returning reader is recognised across days. Everyone else is still
    // counted, without cookies: identity is then a daily hash computed on
    // PostHog's servers, and the project setting "Cookieless server hash mode"
    // must be ON or those events are dropped. opt_out_capturing_by_default is
    // what makes "has not answered yet" count as cookieless; on its own,
    // "on_reject" captures nothing until the visitor answers.
    cookieless_mode: "on_reject",
    opt_out_capturing_by_default: true,
    person_profiles: "never",
    // The PostHog project has session replay on, and it would start for
    // visitors with cookies. The notice does not mention replay, so keep it off.
    disable_session_recording: true,
    autocapture: false,
    capture_pageleave: true,
    // Frontend error visibility — nothing else reports browser errors, least
    // of all on the self-hosted server. Uncaught errors and unhandled
    // rejections become $exception events, with the same cookieless,
    // person-less identity as every other event. Errors swallowed by the
    // React error boundaries are forwarded by hand: reportError() in every
    // boundary file — app/error.tsx, app/abs/[...id]/error.tsx and
    // app/global-error.tsx. A new error.tsx has to do the same; a nested
    // boundary's error never bubbles to the ones above it.
    capture_exceptions: true,
  });
  registerAnalytics(
    (event, props) => {
      posthog.capture(event, props);
    },
    (error, props) => {
      posthog.captureException(error, props);
    },
  );
  registerAnalyticsConsent((granted) => {
    if (granted) posthog.opt_in_capturing({ captureEventName: false });
    else posthog.opt_out_capturing();
  });
}

if (CLARITY_PROJECT_ID) {
  // Clarity records sessions as soon as its tag loads, so the tag itself
  // waits for consent: this only starts it for a visitor who already clicked
  // Accept on an earlier visit. Everyone else gets it from the Accept handler
  // in components/ConsentBar.tsx — or never.
  applyStoredClarityConsent();
}
