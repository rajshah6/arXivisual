"use client";

import Link from "next/link";
import { useEffect, useState, useCallback, useMemo, useRef, use } from "react";
import { Reader } from "@/components/reader/Reader";
import { PaperScene, type ScenePhase } from "@/components/reader/PaperScene";
import { ReaderLoading } from "@/components/reader/ReaderLoading";
import { AccountLine, SignInPrompt, useStartAccess } from "@/components/SignInGate";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { TURNSTILE_ACTION, TurnstileWidget, isTurnstileConfigured, turnstileCData } from "@/components/TurnstileWidget";
import type { Paper, ProcessingStatus } from "@/lib/types";
import { isArxivId, normalizeArxivId } from "@/lib/arxiv-id";
import { track } from "@/lib/analytics";
import { DEMO_PAPER_IDS, getDemoPaper } from "@/lib/mock-data";
import {
  ApiError,
  getPaper,
  processArxivPaper,
  getProcessingStatus,
  toProcessingStatus,
} from "@/lib/api";
import { clearSession, getSession } from "@/lib/auth";

// The three demo papers are bundled with the site and need no processing.
// They still open with a short simulated run, so a first-time visitor sees
// what happens to a paper before the result appears.
const DEMO_JOB_ID = "demo";
const DEMO_DURATION_MS = 5000;
const DEMO_TICK_MS = 50;
const DEMO_HOLD_MS = 1300;
const DEMO_STEPS = [
  { label: "Fetching paper from arXiv", at: 0 },
  { label: "Parsing sections and equations", at: 0.2 },
  { label: "Analyzing concepts for visualization", at: 0.4 },
  { label: "Generating animations", at: 0.6 },
  { label: "Rendering videos", at: 0.8 },
];

function demoStatus(progress: number, total: number): ProcessingStatus {
  let step = DEMO_STEPS[0].label;
  for (const s of DEMO_STEPS) if (progress >= s.at) step = s.label;
  return {
    job_id: DEMO_JOB_ID,
    status: "processing",
    progress,
    sections_completed: Math.floor(progress * total),
    sections_total: total,
    current_step: progress >= 1 ? "Complete" : step,
  };
}

/** Sections with a playable video — same meaning as the gallery's visualization_count. */
function countVideos(paper: Paper): number {
  return paper.sections.filter((s) => s.video_url).length;
}

type PageState =
  | { type: "loading" }
  | { type: "not_found"; arxivId: string }
  // paperPreview: once the backend has stored the paper text (~30% progress),
  // we show the real reader immediately and let videos pop in as they render.
  | { type: "processing"; status: ProcessingStatus; paperPreview?: Paper | null }
  | { type: "ready"; paper: Paper; notice?: string }
  | { type: "error"; message: string };

/**
 * Completion notifier: a ding + (when the tab is hidden) a browser notification
 * and a title flash, so people can safely tab away during the 3-5 minute wait.
 * Everything is gated behind an explicit button click — the click both resumes
 * the AudioContext (autoplay policy) and triggers the permission prompt.
 */
function useCompletionNotifier() {
  const [enabled, setEnabled] = useState(false);
  const audioCtxRef = useRef<AudioContext | null>(null);

  const enable = useCallback(async () => {
    try {
      audioCtxRef.current = audioCtxRef.current ?? new AudioContext();
      await audioCtxRef.current.resume();
    } catch {
      // no audio — notification/title flash still work
    }
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      try {
        await Notification.requestPermission();
      } catch {
        // denied or unsupported — the ding still works
      }
    }
    setEnabled(true);
  }, []);

  const fire = useCallback(
    (title: string, body: string) => {
      if (!enabled) return;
      const ctx = audioCtxRef.current;
      if (ctx) {
        try {
          // Two-note "ding": E6 then B5, short and gentle.
          [[1318.5, 0], [987.8, 0.18]].forEach(([freq, delay]) => {
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = "sine";
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.0001, ctx.currentTime + delay);
            gain.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + delay + 0.02);
            gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + delay + 0.5);
            osc.connect(gain).connect(ctx.destination);
            osc.start(ctx.currentTime + delay);
            osc.stop(ctx.currentTime + delay + 0.55);
          });
        } catch {
          // audio failed — continue with the visual channels
        }
      }
      if (document.hidden) {
        if (typeof Notification !== "undefined" && Notification.permission === "granted") {
          try {
            new Notification(title, { body });
          } catch {
            // notification failed — title flash below still signals
          }
        }
        const originalTitle = document.title;
        document.title = title;
        const restore = () => {
          document.title = originalTitle;
          document.removeEventListener("visibilitychange", restore);
        };
        document.addEventListener("visibilitychange", restore);
      }
    },
    [enabled]
  );

  // Stable identity so consumers can use the notifier in effect deps without
  // tearing the effect down on every render.
  return useMemo(() => ({ enabled, enable, fire }), [enabled, enable, fire]);
}

/**
 * The paper reader. Client component: it owns the fetch/poll/notify state.
 * Rendered by the server `page.tsx` next to it, which exists only to attach
 * per-paper <title>/OpenGraph metadata — `params` is the same promise the
 * server page receives, so `use()` resolves it without an extra round trip.
 */
export function PaperPage({
  params,
}: {
  params: Promise<{ id?: string[] }>;
}) {
  const resolvedParams = use(params);
  const arxivId = normalizeArxivId(resolvedParams.id);
  const absUrl = arxivId ? `https://arxiv.org/abs/${arxivId}` : "https://arxiv.org";

  const [state, setState] = useState<PageState>({ type: "loading" });
  const [jobId, setJobId] = useState<string | null>(null);
  const [startingJob, setStartingJob] = useState(false);
  // Set when the API answers a start with 401: ask for sign-in on the start
  // screen ("expired" = there was a session and it is no longer accepted).
  // `?signin=1` asks up front: it is how sign-in gets tried on production
  // while the API does not require it yet (docs/DEPLOY.md, sign-in rollout).
  // Read once on the client; the start screen is never part of the server
  // render (this component starts in "loading"), so nothing can mismatch.
  const [signInPrompt, setSignInPrompt] = useState<"required" | "expired" | null>(() =>
    typeof window !== "undefined" &&
    new URLSearchParams(window.location.search).get("signin") === "1"
      ? "required"
      : null,
  );
  // Live paper preview while processing (sections appear at ~30% progress,
  // videos pop in during the render phase). Ref, not state: the poll effect's
  // closure would otherwise go stale between status ticks.
  const previewRef = useRef<Paper | null>(null);
  const pollTickRef = useRef(0);
  const notifier = useCompletionNotifier();

  const loadPaper = useCallback(async () => {
    if (!arxivId) {
      setState({ type: "error", message: "No arXiv ID provided" });
      return;
    }

    if (DEMO_PAPER_IDS.has(arxivId)) {
      const total = getDemoPaper(arxivId)?.sections.length ?? 5;
      setState({ type: "processing", status: demoStatus(0, total) });
      return;
    }

    try {
      const paper = await getPaper(arxivId);
      if (paper) {
        setState({ type: "ready", paper });
        return;
      }
      setState({ type: "not_found", arxivId });
    } catch (err) {
      console.error("Error loading paper:", err);
      setState({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to load paper",
      });
    }
  }, [arxivId]);

  const startProcessing = useCallback(async (turnstileToken?: string | null) => {
    if (!arxivId || startingJob) return;
    setStartingJob(true);
    // Read at click time: the session may have changed since this rendered.
    const session = getSession();

    try {
      const response = await processArxivPaper(arxivId, turnstileToken, session?.token);
      // Emitted once the job exists, not on click: job_id is the only key the
      // server-side events (paper_accepted / paper_completed /
      // paper_failed_server) carry, so without it the browser and server
      // funnels cannot be joined.
      track("paper_start", { arxiv_id: arxivId, job_id: response.job_id });
      setJobId(response.job_id);
      setState({
        type: "processing",
        status: {
          job_id: response.job_id,
          status: response.status,
          progress: 0,
          sections_completed: 0,
          sections_total: 0,
          current_step: "Starting",
        },
      });
    } catch (err) {
      // No job was created (rate limit, Turnstile, budget fuse, network), so
      // there is no paper_start; keep the rejected click visible on its own.
      track("paper_start_rejected", {
        arxiv_id: arxivId,
        reason: (err instanceof Error ? err.message : String(err)).slice(0, 200),
      });
      if (err instanceof ApiError && err.status === 401) {
        // Not a failure: the API wants a session (or a fresh one). Drop the
        // dead one and stay on the start screen, which now asks for sign-in.
        clearSession(session?.token);
        setSignInPrompt(session ? "expired" : "required");
        setState({ type: "not_found", arxivId });
        return;
      }
      console.error("Error starting processing:", err);
      setState({
        type: "error",
        message: err instanceof Error ? err.message : "Failed to start processing",
      });
    } finally {
      setStartingJob(false);
    }
  }, [arxivId, startingJob]);

  // Demo run: progress goes 0 to 100% over five seconds, holds for a beat on
  // "Almost ready", then the paper opens.
  const demoRunning = state.type === "processing" && state.status.job_id === DEMO_JOB_ID;
  const demoTotal = demoRunning ? state.status.sections_total : 0;
  useEffect(() => {
    if (!demoRunning) return;

    const startedAt = Date.now();
    let hold: ReturnType<typeof setTimeout> | undefined;
    const timer = setInterval(() => {
      const progress = Math.min((Date.now() - startedAt) / DEMO_DURATION_MS, 1);
      setState({ type: "processing", status: demoStatus(progress, demoTotal) });
      if (progress < 1) return;

      clearInterval(timer);
      hold = setTimeout(async () => {
        const paper = await getPaper(arxivId);
        if (paper) setState({ type: "ready", paper });
      }, DEMO_HOLD_MS);
    }, DEMO_TICK_MS);

    return () => {
      clearInterval(timer);
      if (hold) clearTimeout(hold);
    };
  }, [demoRunning, demoTotal, arxivId]);

  // Status polling. 2 s for the first ~30 s so "Starting…"
  // feels live, then 5 s: a paper takes 5–10 min, and at a flat 2 s this poll
  // was most of the API's traffic — enough to trip its HTTP scale rule into a
  // second replica (billed at the active rate) on 12 of 19 days in Oct 2026.
  // Self-scheduling timeout rather than setInterval so the cadence can change.
  useEffect(() => {
    if (state.type !== "processing" || !jobId) return;

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      if (cancelled) return;
      timer = setTimeout(poll, pollTickRef.current < 15 ? 2000 : 5000);
    };
    const poll = async () => {
      if (cancelled) return;
      let done = false;
      try {
        const response = await getProcessingStatus(jobId);
        const status = toProcessingStatus(response);

        if (response.status === "completed") {
          done = true;
          const paper = await getPaper(arxivId);
          if (paper) {
            track("paper_ready", { arxiv_id: arxivId, job_id: jobId, videos: countVideos(paper) });
            notifier.fire("Your paper is ready", "The visualizations finished rendering — come take a look.");
            setState({ type: "ready", paper });
          } else {
            track("paper_failed", { arxiv_id: arxivId, job_id: jobId, reason: "completed_but_paper_missing" });
            setState({ type: "error", message: "Paper processing completed but paper not found" });
          }
        } else if (response.status === "failed") {
          done = true;
          // The paper text often survives a failed pipeline (e.g. all renders
          // failed) — show what exists instead of a dead end.
          const paper = await getPaper(arxivId).catch(() => null);
          // partial: the text survived (reader shows it), only videos failed.
          track("paper_failed", {
            arxiv_id: arxivId,
            job_id: jobId,
            reason: response.error || "unknown",
            partial: paper !== null,
          });
          if (paper) {
            notifier.fire("Paper processed with problems", "The text is readable, but some visualizations failed.");
            setState({
              type: "ready",
              paper,
              notice:
                response.error ||
                "Some visualizations failed to render. The paper text is available below.",
            });
          } else {
            notifier.fire("Processing failed", response.error || "The paper could not be processed.");
            setState({ type: "error", message: response.error || "Processing failed" });
          }
        } else {
          // Progressive reading: once the backend has stored the paper text
          // (~30% progress), fetch it so the reader renders immediately.
          // During the render phase, refetch every other tick (~10 s at the
          // slow cadence) so each finished video pops into its section live.
          pollTickRef.current += 1;
          const shouldFetchPreview =
            response.progress >= 0.3 &&
            (previewRef.current === null ||
              (response.progress >= 0.75 && pollTickRef.current % 2 === 0));
          if (shouldFetchPreview) {
            const preview = await getPaper(arxivId).catch(() => null);
            if (preview) previewRef.current = preview;
          }
          setState({ type: "processing", status, paperPreview: previewRef.current });
        }
      } catch (err) {
        console.error("Error polling status:", err);
      } finally {
        if (!done) schedule();
      }
    };
    schedule();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [state.type, jobId, arxivId, notifier]);

  useEffect(() => {
    void loadPaper();
  }, [loadPaper]);

  // Refetch while sections still lack videos (late renders trickle in). Keeps
  // polling until EVERY section has its video or the retry budget runs out —
  // the old `some()` stop condition abandoned all but the first-arriving video.
  const missingVideoCount =
    state.type === "ready"
      ? state.paper.sections.filter((s) => !s.video_url).length
      : 0;
  useEffect(() => {
    if (missingVideoCount === 0 || !arxivId) return;
    let retries = 0;
    const maxRetries = 12; // ~2 min
    const refetchInterval = setInterval(async () => {
      retries++;
      if (retries > maxRetries) return clearInterval(refetchInterval);
      const paper = await getPaper(arxivId).catch(() => null);
      if (!paper) return;
      const stillMissing = paper.sections.filter((s) => !s.video_url).length;
      if (stillMissing < missingVideoCount) {
        setState((prev) => ({
          type: "ready",
          paper,
          notice: prev.type === "ready" ? prev.notice : undefined,
        }));
        // missingVideoCount changes -> effect re-runs with a fresh budget,
        // or stops naturally when stillMissing reaches 0.
        clearInterval(refetchInterval);
      }
    }, 10000);
    return () => clearInterval(refetchInterval);
  }, [missingVideoCount, arxivId]);

  // The paper the reader shows: the finished one, or its text while the
  // animations are still rendering.
  const readerPaper =
    state.type === "ready"
      ? state.paper
      : state.type === "processing"
        ? (state.paperPreview ?? null)
        : null;

  return (
    <main className="flex min-h-dvh flex-col">
      <SiteHeader arxivUrl={arxivId ? absUrl : undefined} />

      <div className="flex-1">
        {state.type === "loading" && <ReaderLoading />}

        {state.type === "not_found" && (
          <NotFoundState
            arxivId={state.arxivId}
            absUrl={absUrl}
            onProcess={startProcessing}
            starting={startingJob}
            signInPrompt={signInPrompt}
          />
        )}

        {state.type === "processing" && !state.paperPreview && (
          <ProcessingState status={state.status} notifier={notifier} />
        )}

        {state.type === "error" && <ErrorState message={state.message} onRetry={loadPaper} />}

        {/* Progressive reading: paper text is in the DB — show the real
            reader now; videos pop into their sections as renders finish.
            It is the same Reader before and after the last render lands, so
            the chapter someone is on and what is playing survive completion. */}
        {readerPaper && (
          <>
            {state.type === "ready" && state.notice && <NoticeBanner notice={state.notice} />}
            <Reader paper={readerPaper} absUrl={absUrl} rendering={state.type === "processing"} />
            {state.type === "processing" && (
              <ProcessingNotice status={state.status} notifier={notifier} />
            )}
          </>
        )}
      </div>

      <SiteFooter />
    </main>
  );
}

// === State components ===
//
// Every state that is not the reader shares one composition: a quiet line
// saying which paper, a serif headline saying what is happening, one
// paragraph, then the controls. Same left edge as everything else on the site.

function StateScreen({
  arxivId,
  headline,
  children,
}: {
  arxivId?: string;
  headline: string;
  children: React.ReactNode;
}) {
  return (
    <div className="shell pb-8 pt-10 sm:pt-20">
      {arxivId && <p className="tabular text-[15px] text-quiet">arXiv {arxivId}</p>}
      <h1 className="display mt-3 max-w-[16ch] text-[clamp(40px,6.4vw,84px)]">{headline}</h1>
      {children}
    </div>
  );
}

function NotFoundState({
  arxivId,
  absUrl,
  onProcess,
  starting,
  signInPrompt,
}: {
  arxivId: string;
  absUrl: string;
  onProcess: (turnstileToken?: string | null) => void;
  starting: boolean;
  signInPrompt: "required" | "expired" | null;
}) {
  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const access = useStartAccess(signInPrompt !== null);

  // Anything can be typed after /abs/. Say so plainly instead of offering to
  // visualize something arXiv has never heard of.
  if (!isArxivId(arxivId)) {
    return (
      <StateScreen headline="That isn’t an arXiv ID.">
        <p className="mt-6 max-w-[54ch] text-[17px] leading-relaxed text-copy">
          <span className="break-all text-white">{arxivId}</span> isn&apos;t one. IDs look like
          1706.03762.
        </p>
        <div className="mt-8">
          <Link href="/" prefetch={false} className="btn btn-primary">
            Paste a different paper
          </Link>
        </div>
      </StateScreen>
    );
  }

  // Three ways this screen can stand (components/SignInGate.tsx):
  //   gate     starting needs a session and there is none: Google's button
  //            replaces Start, and Turnstile is not mounted yet (its token is
  //            single-use and would only age while the person signs in)
  //   blocked  signed in, but the account is out of papers or disabled
  //   ready    Start, as it always was (plus who is signed in, if anyone)
  const gate = access.mustSignIn && access.session === null;
  const blocked = access.accountError !== null || access.account?.remaining === 0;
  const canStart = !access.checking && !gate && !blocked;
  const waitingForCheck = canStart && isTurnstileConfigured() && !turnstileToken;
  const arxivLink = (
    <a href={absUrl} target="_blank" rel="noreferrer" className="link text-[15px]">
      Read the original on arXiv
    </a>
  );
  return (
    <StateScreen arxivId={arxivId} headline="This paper hasn’t been animated yet.">
      <p className="mt-6 max-w-[54ch] text-[17px] leading-relaxed text-copy">
        It takes five to ten minutes. The text is ready after about one.
      </p>

      <div className="mt-8">
        {gate ? (
          <>
            <SignInPrompt
              arxivId={arxivId}
              clientId={access.config?.googleClientId ?? null}
              dailyLimit={access.config?.dailyLimit ?? null}
              expired={signInPrompt === "expired"}
            />
            <div className="mt-6">{arxivLink}</div>
          </>
        ) : (
          <>
            {canStart && (
              <TurnstileWidget onToken={setTurnstileToken} action={TURNSTILE_ACTION} cData={turnstileCData(arxivId)} />
            )}
            <div className="mt-2 flex flex-wrap items-center gap-x-6 gap-y-4">
              <button
                type="button"
                onClick={() => onProcess(turnstileToken)}
                disabled={starting || !canStart || waitingForCheck}
                className="btn btn-primary"
              >
                {starting ? "Starting" : waitingForCheck ? "Checking you’re human" : "Visualize paper"}
              </button>
              {arxivLink}
            </div>
            {access.session && (
              <AccountLine
                session={access.session}
                account={access.account}
                accountError={access.accountError}
              />
            )}
          </>
        )}
      </div>
    </StateScreen>
  );
}

function formatTimeLeft(seconds: number): string {
  if (seconds < 60) return "Less than a minute left";
  const mins = Math.round(seconds / 60);
  return `About ${mins} ${mins === 1 ? "minute" : "minutes"} left`;
}

/**
 * Honest pipeline phases, mapped to the progress values the worker actually
 * writes (0.10 fetch, 0.30 stored, 0.50 generation, 0.75+ rendering). The
 * previous five steps used thresholds the backend never emits, so the UI
 * routinely claimed steps were done before they had started.
 *
 * estSeconds also sets how wide each phase is drawn on the track, so the
 * playhead moves at roughly the speed of the clock rather than racing through
 * the quick first phase and crawling through rendering.
 */
const PIPELINE_PHASES = [
  {
    label: "Read the paper",
    headline: "Reading the paper",
    detail: "The text shows up here in about a minute.",
    start: 0.0,
    end: 0.3,
    estSeconds: 40,
  },
  {
    label: "Write the animations",
    headline: "Writing the animations",
    detail: "A storyboard, code and narration for each key idea.",
    start: 0.3,
    end: 0.75,
    estSeconds: 110,
  },
  {
    label: "Render the videos",
    headline: "Rendering the videos",
    detail: "They finish one at a time.",
    start: 0.75,
    end: 1.0,
    estSeconds: 240,
  },
] as const;

function estimateSecondsLeft(status: ProcessingStatus): number {
  const p = status.progress;
  let remaining = 0;
  for (const phase of PIPELINE_PHASES) {
    if (p >= phase.end) continue;
    if (p <= phase.start) {
      remaining += phase.estSeconds;
    } else {
      remaining += phase.estSeconds * ((phase.end - p) / (phase.end - phase.start));
    }
  }
  // During rendering the honest signal is the per-video counter.
  if (p >= 0.75 && status.sections_total > 0) {
    const videosLeft = Math.max(0, status.sections_total - status.sections_completed);
    remaining = videosLeft * 55;
  }
  return Math.round(remaining);
}

function NotifyButton({
  notifier,
  compact = false,
}: {
  notifier: ReturnType<typeof useCompletionNotifier>;
  compact?: boolean;
}) {
  if (notifier.enabled) {
    return (
      <p role="status" className={`text-quiet ${compact ? "text-sm" : "text-[15px]"}`}>
        {compact
          ? "We’ll let you know."
          : "We’ll notify you. You can switch tabs."}
      </p>
    );
  }
  return (
    <button
      type="button"
      onClick={notifier.enable}
      className={`btn btn-secondary ${compact ? "btn-small" : ""}`}
    >
      Notify me when it&apos;s ready
    </button>
  );
}

/**
 * The wait. Five to ten minutes is long enough that the screen has to be
 * worth watching and has to answer three questions at a glance: what is
 * happening now, how far along it is, and whether it is safe to leave.
 *
 * It is laid out as the reader it is about to become. The stage shows the
 * paper turning into the stuff of the animations (see PaperScene), following
 * the real pipeline phase; the track under it is the reader's scene scrubber
 * with the three phases as its scenes.
 */
function ProcessingState({
  status,
  notifier,
}: {
  status: ProcessingStatus;
  notifier: ReturnType<typeof useCompletionNotifier>;
}) {
  const p = Math.max(0, Math.min(1, status.progress));
  const finished = p >= 1;
  const currentIndex = finished
    ? PIPELINE_PHASES.length - 1
    : PIPELINE_PHASES.findIndex((phase) => p < phase.end);
  const current = PIPELINE_PHASES[currentIndex];
  const videosKnown = p >= 0.75 && status.sections_total > 0;
  const isDemo = status.job_id === DEMO_JOB_ID;
  const scenePhase: ScenePhase = finished
    ? "done"
    : (["reading", "writing", "rendering"] as const)[currentIndex];
  const step = status.current_step || "Starting";

  return (
    <div>
      <div className="shell pb-5 pt-1 sm:pt-3">
        <h1 className="title max-w-[44ch] text-[clamp(21px,2.2vw,29px)]">
          {finished ? "Almost ready" : current.headline}
        </h1>
        <p className="mt-1.5 text-[15px] text-quiet">{finished ? "Opening the paper." : current.detail}</p>
      </div>

      <div className="stage-wrap">
        <div className="stage">
          <PaperScene
            phase={scenePhase}
            done={status.sections_completed}
            total={status.sections_total}
            quick={isDemo}
          />
        </div>
      </div>

      <div className="shell mt-3 sm:mt-4">
        <div
          role="progressbar"
          aria-label="Progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(p * 100)}
          aria-valuetext={`${current.label}, ${Math.round(p * 100)} percent`}
          className="timeline pointer-events-none"
        >
          {PIPELINE_PHASES.map((phase, i) => {
            const within = Math.max(0, Math.min(1, (p - phase.start) / (phase.end - phase.start)));
            return (
              <div
                key={phase.label}
                className="timeline-seg"
                data-played={within >= 1}
                style={{ flexGrow: phase.estSeconds }}
              >
                {i === currentIndex && !finished && (
                  <>
                    <span
                      className="timeline-fill"
                      style={{
                        width: `${within * 100}%`,
                        transition: isDemo ? "width 80ms linear" : "width 900ms ease-out",
                      }}
                    />
                    <span
                      className="playhead playhead-live"
                      style={{
                        left: `${within * 100}%`,
                        transition: isDemo ? "left 80ms linear" : "left 900ms ease-out",
                      }}
                    />
                  </>
                )}
              </div>
            );
          })}
        </div>

        <div className="mt-0.5 flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 text-[15px]">
          <p className="tabular text-ink">
            {videosKnown && !finished
              ? `${step}, ${status.sections_completed} of ${status.sections_total}`
              : step}
          </p>
          <p className="tabular text-quiet">
            {finished || isDemo ? "" : formatTimeLeft(estimateSecondsLeft(status))}
          </p>
        </div>

        {/* Notify: lets people safely tab away during the wait. A demo run is
            over in five seconds, so there is nothing to be notified about. */}
        {!isDemo && (
          <div className="mt-7">
            <NotifyButton notifier={notifier} />
          </div>
        )}
      </div>
    </div>
  );
}

/**
 * Compact status shown while the reader is already visible (progressive
 * reading) but videos are still rendering. Fixed bottom-center, out of the way.
 * Keeps the `processing-pill` hook that globals.css uses to lift it clear of
 * the consent bar on phones.
 */
function ProcessingNotice({
  status,
  notifier,
}: {
  status: ProcessingStatus;
  notifier: ReturnType<typeof useCompletionNotifier>;
}) {
  const progressPercent = Math.round(status.progress * 100);
  const isRendering = status.progress >= 0.75;

  return (
    <div
      role="status"
      className="processing-pill fade-in fixed inset-x-4 bottom-4 z-40 flex items-center gap-x-4 rounded-md border border-track bg-black py-2.5 pl-4 pr-2.5 text-[15px] sm:inset-x-auto sm:bottom-5 sm:left-1/2 sm:w-max sm:max-w-[calc(100vw-4rem)] sm:-translate-x-1/2"
    >
      <span aria-hidden className="relative h-2.5 w-2.5 flex-none">
        <span className="playhead playhead-live left-1/2 top-1/2 h-2.5 w-2.5 [margin:-5px_0_0_-5px]" />
      </span>
      <span className="tabular min-w-0 py-1 text-ink">
        {isRendering && status.sections_total > 0
          ? `Rendering animations, ${status.sections_completed} of ${status.sections_total} done`
          : `${status.current_step || "Processing"}, ${progressPercent}%`}
      </span>
      <span className="hidden flex-none sm:block">
        <NotifyButton notifier={notifier} compact />
      </span>
    </div>
  );
}

/** Notice for partial failures — the paper is readable, but honest. */
function NoticeBanner({ notice }: { notice: string }) {
  const [dismissed, setDismissed] = useState(false);
  if (dismissed) return null;
  return (
    <div className="shell pb-4">
      <div
        role="status"
        className="flex items-start justify-between gap-4 rounded-md border border-track px-4 py-3 text-[15px]"
      >
        <p className="text-ink">{notice}</p>
        <button
          type="button"
          onClick={() => setDismissed(true)}
          className="nav-link flex-none cursor-pointer"
        >
          Dismiss
        </button>
      </div>
    </div>
  );
}

function ErrorState({
  message,
  onRetry,
}: {
  message: string;
  onRetry: () => void;
}) {
  // API errors arrive as "[429] sentence" (the prefix keeps them sliceable in
  // analytics); readers only need the sentence.
  const sentence = message.replace(/^\[\d+\]\s*/, "");
  return (
    <StateScreen headline="That didn’t work.">
      <p role="alert" className="mt-6 max-w-[54ch] text-[17px] leading-relaxed text-copy">
        {sentence}
      </p>
      <div className="mt-8 flex flex-wrap items-center gap-x-6 gap-y-4">
        <button type="button" onClick={onRetry} className="btn btn-primary">
          Try again
        </button>
        <Link href="/explore" prefetch={false} className="link text-[15px]">
          All papers
        </Link>
      </div>
    </StateScreen>
  );
}
