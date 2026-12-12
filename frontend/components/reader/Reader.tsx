"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MarkdownContent } from "@/components/MarkdownContent";
import { VideoFeedback } from "@/components/VideoFeedback";
import { FullscreenIcon, PauseIcon, PlayIcon, ReplayIcon, VolumeIcon } from "@/components/icons";
import { Scrubber } from "@/components/reader/Scrubber";
import { arxivYear } from "@/lib/arxiv-id";
import { formatClock, longAuthors, plural } from "@/lib/format";
import {
  buildChapters,
  buildStops,
  resolveStopIndex,
  type Chapter,
  type Stop,
} from "@/lib/section-model";
import type { Paper } from "@/lib/types";

type Phase = "idle" | "loading" | "playing" | "paused" | "ended" | "error";
type Playback = { key: string; phase: Phase; time: number };

const IDLE: Playback = { key: "", phase: "idle", time: 0 };

/** Papers with more scenes than this keep equal-width segments rather than
 *  spending a metadata request per video up front. */
const MAX_PROBED_SCENES = 12;

/** Length of a video without playing it: metadata only, one at a time. */
function probeDuration(url: string): Promise<number | null> {
  return new Promise((resolve) => {
    const probe = document.createElement("video");
    const finish = (value: number | null) => {
      window.clearTimeout(timer);
      probe.removeAttribute("src");
      probe.load();
      resolve(value);
    };
    const timer = window.setTimeout(() => finish(null), 8000);
    probe.preload = "metadata";
    probe.muted = true;
    probe.onloadedmetadata = () => finish(Number.isFinite(probe.duration) ? probe.duration : null);
    probe.onerror = () => finish(null);
    probe.src = url;
  });
}

/**
 * The paper reader. A stage that plays one scene at a time, a timeline of
 * every scene underneath, and the section the scene belongs to as an article
 * below that. Nothing scroll-jacks: the page is an ordinary page.
 */
export function Reader({
  paper,
  absUrl,
  rendering = false,
}: {
  paper: Paper;
  absUrl: string;
  /** Videos are still being rendered: empty chapters say so instead of "no animation". */
  rendering?: boolean;
}) {
  const chapters = useMemo(() => buildChapters(paper), [paper]);
  const stops = useMemo(() => buildStops(chapters), [chapters]);

  const [currentKey, setCurrentKey] = useState<string | null>(null);
  const index = resolveStopIndex(stops, currentKey);
  const stop: Stop | undefined = stops[index];
  const scene = stop?.scene ?? null;
  const stopKey = stop?.key ?? "";

  // Playback state carries the stop it belongs to, so switching scenes (or a
  // video arriving for a text-only chapter) reads as a clean idle state with
  // no reset effect.
  const [playback, setPlayback] = useState<Playback>(IDLE);
  const phase: Phase = scene && playback.key === stopKey ? playback.phase : "idle";
  const time = playback.key === stopKey ? playback.time : 0;

  const [durations, setDurations] = useState<Record<string, number>>({});
  const [muted, setMuted] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const topRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const sectionsRef = useRef<HTMLDetailsElement>(null);
  // What to do once the next video has metadata: start it, and where.
  const intentRef = useRef<{ key: string; play: boolean; frac: number } | null>(null);
  // One automatic reload per source: the video host occasionally answers 429
  // under load and <video> surfaces that as a permanent error otherwise.
  const retriedForUrl = useRef<string | null>(null);
  const retryTimer = useRef<number | undefined>(undefined);

  const duration = scene ? (durations[scene.url] ?? 0) : 0;
  const fraction = duration > 0 ? Math.max(0, Math.min(1, time / duration)) : 0;
  const nextStop = stops[index + 1];

  // --- Measure the other scenes, quietly, so the timeline can be drawn to
  // scale. Sequential and metadata-only; a failure just leaves that segment
  // unmeasured and the bar keeps equal widths.
  const sceneUrls = useMemo(
    () => stops.flatMap((s) => (s.scene ? [s.scene.url] : [])),
    [stops],
  );
  const durationsRef = useRef(durations);
  useEffect(() => {
    durationsRef.current = durations;
  }, [durations]);
  useEffect(() => {
    if (sceneUrls.length === 0 || sceneUrls.length > MAX_PROBED_SCENES) return;
    let cancelled = false;
    const start = window.setTimeout(async () => {
      for (const url of sceneUrls) {
        if (cancelled) return;
        if (durationsRef.current[url]) continue;
        const seconds = await probeDuration(url);
        if (cancelled) return;
        if (seconds) setDurations((d) => (d[url] ? d : { ...d, [url]: seconds }));
      }
    }, 600);
    return () => {
      cancelled = true;
      window.clearTimeout(start);
    };
  }, [sceneUrls]);

  useEffect(() => () => window.clearTimeout(retryTimer.current), []);

  useEffect(() => {
    function onFullscreenChange() {
      const el = document.fullscreenElement;
      setIsFullscreen(Boolean(el && (el === stageRef.current || el === videoRef.current)));
    }
    document.addEventListener("fullscreenchange", onFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange);
  }, []);

  // --- Actions

  const togglePlay = useCallback(() => {
    const v = videoRef.current;
    if (!v) return;
    if (v.paused || v.ended) void v.play().catch(() => {});
    else v.pause();
  }, []);

  const seekTo = useCallback(
    (seconds: number) => {
      const v = videoRef.current;
      if (!v) return;
      const max = Number.isFinite(v.duration) ? v.duration : 0;
      const clamped = Math.max(0, Math.min(max, seconds));
      v.currentTime = clamped;
      // Reflect the move immediately; timeupdate only arrives a few times a second.
      setPlayback((p) => {
        const sameStop = p.key === stopKey;
        const wasEnded = sameStop && p.phase === "ended";
        return {
          key: stopKey,
          phase: wasEnded ? "paused" : sameStop ? p.phase : "paused",
          time: clamped,
        };
      });
    },
    [stopKey],
  );

  /** Move to another stop. From the stage and the timeline this also plays;
   *  from the text (chapter list, "Up next") it only navigates. */
  const goTo = useCallback(
    (targetIndex: number, opts: { play: boolean; at?: number; reveal?: boolean }) => {
      const target = stops[targetIndex];
      if (!target) return;

      if (opts.reveal) {
        const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        const top = topRef.current?.getBoundingClientRect().top ?? 0;
        if (top < 0) {
          topRef.current?.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
        }
      }

      if (target.key === stopKey) {
        const v = videoRef.current;
        if (v && target.scene) {
          if (opts.at !== undefined) {
            // A seek that lands before the metadata does replaces the one
            // still waiting for it.
            if (intentRef.current?.key === stopKey) intentRef.current.frac = opts.at;
            seekTo(opts.at * (v.duration || 0));
          }
          if (opts.play && (v.paused || v.ended)) void v.play().catch(() => {});
        }
        return;
      }

      videoRef.current?.pause();
      const known = target.scene ? (durations[target.scene.url] ?? 0) : 0;
      const frac = opts.at ?? 0;
      const at = frac * known;
      // The fraction, not seconds: a scene that has not been measured yet
      // still starts where it was clicked once its length is known.
      intentRef.current = target.scene ? { key: target.key, play: opts.play, frac } : null;
      setCurrentKey(target.key);
      setPlayback({
        key: target.key,
        phase: target.scene && opts.play ? "loading" : "idle",
        time: at,
      });
    },
    [stops, stopKey, durations, seekTo],
  );

  const toggleFullscreen = useCallback(async () => {
    const stage = stageRef.current;
    const video = videoRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
        return;
      }
      if (stage.requestFullscreen) {
        await stage.requestFullscreen();
        return;
      }
    } catch {
      // Fall through to the iOS-only video fullscreen below.
    }
    const iosVideo = video as (HTMLVideoElement & { webkitEnterFullscreen?: () => void }) | null;
    iosVideo?.webkitEnterFullscreen?.();
  }, []);

  const pickChapter = useCallback(
    (chapterId: string) => {
      const target = stops.findIndex((s) => s.chapter.id === chapterId);
      if (target === -1) return;
      // Fold the phone's section list away again once a section is chosen.
      sectionsRef.current?.removeAttribute("open");
      goTo(target, { play: false, reveal: true });
    },
    [stops, goTo],
  );

  // Keyboard, when nothing else has focus: the keys every video player uses.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.target !== document.body || e.metaKey || e.ctrlKey || e.altKey) return;
      const v = videoRef.current;
      if (!v) return;
      if (e.key === " " || e.key === "k") {
        e.preventDefault();
        togglePlay();
      } else if (e.key === "ArrowLeft") {
        seekTo(v.currentTime - 5);
      } else if (e.key === "ArrowRight") {
        seekTo(v.currentTime + 5);
      } else if (e.key === "m") {
        setMuted((m) => !m);
      } else if (e.key === "f") {
        void toggleFullscreen();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [togglePlay, seekTo, toggleFullscreen]);

  // --- Derived labels

  const year = arxivYear(paper.paper_id);
  const byline = [longAuthors(paper.authors), year].filter(Boolean).join(", ");
  const sceneCount = sceneUrls.length;
  const allMeasured = sceneCount > 0 && sceneUrls.every((url) => durations[url] > 0);
  const totalSeconds = allMeasured ? sceneUrls.reduce((sum, url) => sum + durations[url], 0) : 0;

  if (!stop) {
    return (
      <div className="shell py-24">
        <h1 className="display max-w-[20ch] text-[clamp(34px,5vw,60px)]">{paper.title}</h1>
        <p className="mt-5 max-w-[56ch] text-quiet">
          Nothing to show for this paper yet.{" "}
          <a href={absUrl} target="_blank" rel="noreferrer" className="link">
            Read the original on arXiv
          </a>
          .
        </p>
      </div>
    );
  }

  const sceneName = scene?.concept || stop.chapter.title;
  const transportLabel =
    phase === "ended" ? "Replay scene" : phase === "playing" ? "Pause" : "Play";

  return (
    <div ref={topRef} className="scroll-mt-4">
      <div className="shell pb-5 pt-1 sm:pt-3">
        <h1 className="title max-w-[44ch] text-[clamp(21px,2.2vw,29px)]">{paper.title}</h1>
        {byline && <p className="mt-1.5 text-[15px] text-quiet">{byline}</p>}
      </div>

      {/* ---------- Player: stage + transport ----------
          On a phone held upright the player pins to the top once a scene has
          started, so the animation stays in view while the text scrolls
          under it (see .player in globals.css). */}
      <div className="player" data-pinned={scene && phase !== "idle" ? "true" : undefined}>
      <div className="stage-wrap">
        <div ref={stageRef} className="stage">
          {scene && (
            <video
              key={scene.url}
              ref={videoRef}
              src={scene.url}
              aria-label={sceneName}
              playsInline
              preload="metadata"
              muted={muted}
              controls={isFullscreen}
              onPlay={() => {
                // Remember which stop this is: videos that arrive while it
                // plays must not shift the selection out from under it.
                setCurrentKey(stopKey);
                setPlayback((p) => ({
                  key: stopKey,
                  phase: "playing",
                  time: p.key === stopKey ? p.time : 0,
                }));
              }}
              onPause={(e) => {
                if (e.currentTarget.ended) return;
                setPlayback((p) =>
                  p.key === stopKey && p.phase === "playing" ? { ...p, phase: "paused" } : p,
                );
              }}
              onEnded={() =>
                setPlayback((p) => ({ key: stopKey, phase: "ended", time: p.time }))
              }
              onTimeUpdate={(e) => {
                const t = e.currentTarget.currentTime;
                setPlayback((p) => (p.key === stopKey ? { ...p, time: t } : p));
              }}
              onLoadedMetadata={(e) => {
                const v = e.currentTarget;
                const url = scene.url;
                if (Number.isFinite(v.duration) && v.duration > 0) {
                  setDurations((d) => (d[url] ? d : { ...d, [url]: v.duration }));
                }
                const intent = intentRef.current;
                if (intent && intent.key === stopKey) {
                  intentRef.current = null;
                  if (intent.frac > 0 && Number.isFinite(v.duration) && v.duration > 0) {
                    v.currentTime = intent.frac * v.duration;
                  }
                  if (intent.play) {
                    v.play().catch(() =>
                      setPlayback((p) => (p.key === stopKey ? { ...p, phase: "idle" } : p)),
                    );
                  }
                }
              }}
              onError={(e) => {
                const v = e.currentTarget;
                const url = scene.url;
                if (retriedForUrl.current !== url) {
                  retriedForUrl.current = url;
                  retryTimer.current = window.setTimeout(() => v.load(), 2000);
                  return;
                }
                setPlayback({ key: stopKey, phase: "error", time: 0 });
              }}
            />
          )}

          {/* Title card: what the stage shows before a scene starts, and for
              chapters with nothing to play. */}
          {(!scene || phase === "idle") && (
            <TitleCard
              stop={stop}
              total={chapters.length}
              duration={duration}
              rendering={rendering}
              onPlay={scene ? togglePlay : undefined}
            />
          )}

          {scene && (phase === "playing" || phase === "paused") && !isFullscreen && (
            <button
              type="button"
              onClick={togglePlay}
              aria-label={phase === "playing" ? "Pause" : "Play"}
              className="absolute inset-0 cursor-pointer"
            />
          )}

          {scene && phase === "ended" && (
            <div className="fade-in absolute inset-0 grid place-items-center bg-black/90 px-6 text-center">
              <div>
                {nextStop ? (
                  <>
                    <p className="text-[15px] text-quiet">Up next</p>
                    <p className="display mx-auto mt-2 max-w-[22ch] text-[clamp(24px,3.6vw,48px)]">
                      {nextStop.chapter.id === stop.chapter.id && nextStop.scene?.concept
                        ? nextStop.scene.concept
                        : nextStop.chapter.title}
                    </p>
                  </>
                ) : (
                  <p className="display text-[clamp(24px,3.6vw,48px)]">End of paper</p>
                )}
                <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
                  {nextStop && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => goTo(index + 1, { play: true })}
                    >
                      {nextStop.scene ? "Play next scene" : "Go to next section"}
                    </button>
                  )}
                  <button type="button" className="btn btn-secondary" onClick={togglePlay}>
                    Replay
                  </button>
                </div>
              </div>
            </div>
          )}

          {scene && phase === "error" && (
            <div role="alert" className="absolute inset-0 grid place-items-center bg-black px-6 text-center">
              <div>
                <p className="title text-[clamp(20px,2.4vw,28px)]">This animation didn&apos;t load.</p>
                <button
                  type="button"
                  className="btn btn-secondary mt-5"
                  onClick={() => {
                    retriedForUrl.current = null;
                    intentRef.current = { key: stopKey, play: true, frac: 0 };
                    setPlayback({ key: stopKey, phase: "loading", time: 0 });
                    videoRef.current?.load();
                  }}
                >
                  Try again
                </button>
              </div>
            </div>
          )}
        </div>
      </div>

      <div className="shell mt-3 sm:mt-4">
        <div className="flex items-center gap-3 sm:gap-4">
          <button
            type="button"
            className="disc"
            onClick={togglePlay}
            disabled={!scene || phase === "error"}
            aria-label={transportLabel}
            style={!scene || phase === "error" ? { opacity: 0.35, cursor: "default" } : undefined}
          >
            {phase === "ended" ? (
              <ReplayIcon size={22} />
            ) : phase === "playing" ? (
              <PauseIcon size={22} />
            ) : (
              <PlayIcon size={22} className="translate-x-px" />
            )}
          </button>

          <div className="min-w-0 flex-1">
            <Scrubber
              stops={stops}
              index={index}
              fraction={phase === "ended" ? 1 : fraction}
              durations={durations}
              smooth={phase === "playing"}
              onPick={(i, at) => goTo(i, { play: true, at })}
              onScrub={(at) => seekTo(at * (videoRef.current?.duration || duration || 0))}
              onStep={(seconds) => seekTo((videoRef.current?.currentTime ?? 0) + seconds)}
            />
          </div>

          <div className="-mr-2 flex items-center">
            <button
              type="button"
              className="icon-btn hidden sm:inline-grid"
              onClick={() => setMuted((m) => !m)}
              aria-label={muted ? "Unmute" : "Mute"}
              aria-pressed={muted}
            >
              <VolumeIcon muted={muted} />
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={toggleFullscreen}
              disabled={!scene}
              aria-label={isFullscreen ? "Exit full screen" : "Full screen"}
            >
              <FullscreenIcon active={isFullscreen} />
            </button>
          </div>
        </div>
      </div>
      </div>

      <div className="shell">
        <div className="mt-0.5 flex items-baseline justify-between gap-4 pl-[60px] text-[15px] sm:pl-[64px]">
          <p className="min-w-0 truncate text-ink">
            <span className="tabular text-quiet">{stop.chapter.number}.</span> {sceneName}
          </p>
          <p className="tabular shrink-0 text-quiet">
            {scene
              ? duration > 0
                ? `${formatClock(time)} of ${formatClock(duration)}`
                : formatClock(time)
              : rendering
                ? "Rendering"
                : "No animation"}
          </p>
        </div>
      </div>

      {/* Phones and tablets: the section list sits here, folded into one row,
          instead of at the far end of the article. */}
      <div className="shell mt-5 lg:hidden">
        <details ref={sectionsRef} className="group rule border-b border-rule">
          <summary className="flex min-h-12 cursor-pointer list-none items-center justify-between gap-4 text-[15px] [&::-webkit-details-marker]:hidden">
            <span className="font-semibold text-ink">Sections</span>
            <span className="tabular flex items-center gap-2 text-quiet">
              {stop.chapter.number} of {chapters.length}
              <Chevron />
            </span>
          </summary>
          <div className="pb-2">
            <ChapterList
              chapters={chapters}
              currentId={stop.chapter.id}
              durations={durations}
              rendering={rendering}
              onPick={pickChapter}
            />
          </div>
        </details>
      </div>

      {/* ---------- Article + contents ---------- */}
      <div className="shell mt-10 grid gap-x-16 gap-y-12 sm:mt-14 lg:mt-16 lg:grid-cols-[minmax(0,1fr)_320px]">
        <Article
          key={stop.chapter.id}
          chapter={stop.chapter}
          vizId={scene?.vizId ?? ""}
          next={nextStop ?? null}
          nextDuration={nextStop?.scene ? (durations[nextStop.scene.url] ?? 0) : 0}
          absUrl={absUrl}
          onNext={() => goTo(index + 1, { play: false, reveal: true })}
          onRestart={() => goTo(0, { play: false, reveal: true })}
        />

        <aside className="lg:sticky lg:top-6 lg:self-start">
          <div className="hidden lg:block">
            <div className="flex items-baseline justify-between gap-4">
              <h2 className="text-[15px] font-semibold text-ink">Sections</h2>
              {sceneCount > 0 && (
                <p className="tabular text-sm text-quiet">
                  {plural(sceneCount, "animation")}
                  {totalSeconds > 0 ? `, ${formatClock(totalSeconds)}` : ""}
                </p>
              )}
            </div>
            <ChapterList
              chapters={chapters}
              currentId={stop.chapter.id}
              durations={durations}
              rendering={rendering}
              onPick={pickChapter}
            />
          </div>

          {paper.abstract && (
            <details className="group rule lg:mt-6">
              <summary className="flex min-h-12 cursor-pointer list-none items-center justify-between text-[15px] font-semibold text-ink lg:min-h-14 [&::-webkit-details-marker]:hidden">
                Abstract
                <span className="text-quiet">
                  <Chevron />
                </span>
              </summary>
              {/* Abstracts carry TeX ($\tilde{O}$, \emph{}); render them like section text. */}
              <MarkdownContent content={paper.abstract} className="prose-small pb-2" />
            </details>
          )}
        </aside>
      </div>
    </div>
  );
}

function Chevron() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="18"
      height="18"
      aria-hidden
      className="transition-transform group-open:rotate-180"
    >
      <path
        d="m6 9 6 6 6-6"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** The stage at rest: a film title card, with the play button on it. */
function TitleCard({
  stop,
  total,
  duration,
  rendering,
  onPlay,
}: {
  stop: Stop;
  total: number;
  duration: number;
  rendering: boolean;
  onPlay?: () => void;
}) {
  // A scene is introduced by its own name (what the animation shows) when the
  // pipeline gave it one; the section title is the article heading below.
  const heading = stop.scene?.concept || stop.chapter.title;
  const body = (
    <>
      <span className="tabular block text-[13px] text-quiet sm:text-[15px]">
        {stop.chapter.number} of {total}
      </span>
      <span
        className={`display mx-auto mt-2 block sm:mt-3 ${
          heading.length > 44
            ? "max-w-[26ch] text-[clamp(19px,3.3vw,44px)] leading-[1.1]"
            : "max-w-[20ch] text-[clamp(22px,4.4vw,58px)]"
        }`}
      >
        {heading}
      </span>
      {onPlay ? (
        <span className="mt-4 flex items-center justify-center gap-3 sm:mt-7">
          <span className="disc h-11 w-11 group-hover:bg-blue sm:h-14 sm:w-14">
            <PlayIcon size={24} className="translate-x-px" />
          </span>
          <span className="text-left text-[14px] leading-snug text-quiet sm:text-[15px]">
            <span className="block text-ink">Play animation</span>
            {duration > 0 ? `${formatClock(duration)}, narrated` : "Narrated"}
          </span>
        </span>
      ) : (
        <span className="mx-auto mt-3 block max-w-[40ch] text-[14px] text-quiet sm:mt-5 sm:text-[15px]">
          {rendering ? "Animation still rendering" : "No animation for this section"}
        </span>
      )}
    </>
  );

  const frame = "absolute inset-0 grid place-items-center bg-black px-5 text-center";
  return onPlay ? (
    <button type="button" onClick={onPlay} aria-label={`Play animation: ${heading}`} className={`group cursor-pointer ${frame}`}>
      <span>{body}</span>
    </button>
  ) : (
    <div className={frame}>
      <div>{body}</div>
    </div>
  );
}

function ChapterList({
  chapters,
  currentId,
  durations,
  rendering,
  onPick,
}: {
  chapters: Chapter[];
  currentId: string;
  durations: Record<string, number>;
  rendering: boolean;
  onPick: (chapterId: string) => void;
}) {
  return (
    <ol className="mt-3">
      {chapters.map((chapter) => {
        const current = chapter.id === currentId;
        const measured = chapter.scenes.every((s) => durations[s.url] > 0);
        const seconds = chapter.scenes.reduce((sum, s) => sum + (durations[s.url] ?? 0), 0);
        const meta =
          chapter.scenes.length === 0
            ? rendering
              ? "Rendering"
              : "Text"
            : measured
              ? formatClock(seconds)
              : "";
        return (
          <li key={chapter.id} className="rule first:border-t-0">
            <button
              type="button"
              onClick={() => onPick(chapter.id)}
              aria-current={current ? "true" : undefined}
              className="group grid w-full cursor-pointer grid-cols-[1.75rem_minmax(0,1fr)_auto] items-baseline gap-x-1 py-3 text-left text-[15px] leading-snug"
            >
              <span className={`tabular ${current ? "text-yellow" : "text-faint"}`}>
                {chapter.number}
              </span>
              <span className={`transition-colors group-hover:text-white ${current ? "text-white" : "text-quiet"}`}>
                {chapter.title}
              </span>
              <span className={`tabular pl-3 text-sm ${current ? "text-yellow" : "text-faint"}`}>
                {meta}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

function Article({
  chapter,
  vizId,
  next,
  nextDuration,
  absUrl,
  onNext,
  onRestart,
}: {
  chapter: Chapter;
  vizId: string;
  next: Stop | null;
  nextDuration: number;
  absUrl: string;
  onNext: () => void;
  onRestart: () => void;
}) {
  const nextIsSameChapter = next?.chapter.id === chapter.id;
  const nextTitle =
    next && nextIsSameChapter && next.scene?.concept ? next.scene.concept : next?.chapter.title;

  return (
    <article className="fade-in min-w-0 max-w-[68ch]">
      <h2 className="display text-[clamp(28px,3.2vw,40px)] leading-[1.08]">{chapter.title}</h2>
      <MarkdownContent content={chapter.body} className="mt-6 sm:mt-8" />

      {vizId && (
        <div className="rule mt-10 pt-5">
          <VideoFeedback key={vizId} vizId={vizId} />
        </div>
      )}

      {next ? (
        <button
          type="button"
          onClick={onNext}
          className="group rule mt-10 flex w-full cursor-pointer items-end justify-between gap-6 pt-5 text-left"
        >
          <span className="min-w-0">
            <span className="block text-[15px] text-quiet">Up next</span>
            <span className="title mt-1 block text-[clamp(22px,2.4vw,28px)] underline decoration-transparent decoration-1 underline-offset-[5px] transition-colors group-hover:text-white group-hover:decoration-blue">
              {nextTitle}
            </span>
          </span>
          <span className="tabular shrink-0 pb-1 text-[15px] text-quiet">
            {next.scene ? (nextDuration > 0 ? formatClock(nextDuration) : "") : "Text"}
          </span>
        </button>
      ) : (
        <div className="rule mt-10 pt-5">
          <p className="title text-[clamp(22px,2.4vw,28px)]">End of paper</p>
          <p className="mt-3 flex flex-wrap gap-x-6 gap-y-2 text-[15px]">
            <button type="button" onClick={onRestart} className="link cursor-pointer">
              Back to the start
            </button>
            <a href={absUrl} target="_blank" rel="noreferrer" className="link">
              Original on arXiv
            </a>
            <Link href="/explore" prefetch={false} className="link">
              All papers
            </Link>
          </p>
        </div>
      )}
    </article>
  );
}
