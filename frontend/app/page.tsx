"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { PauseIcon, PlayIcon } from "@/components/icons";
import { extractArxivId } from "@/lib/arxiv-id";
import { FEATURED, HERO_SCENE } from "@/lib/featured";
import { formatClock, plural } from "@/lib/format";

export default function Home() {
  const router = useRouter();
  const fieldId = useId();
  const hintId = useId();
  const [value, setValue] = useState("");
  const [touched, setTouched] = useState(false);

  const parsedId = useMemo(() => extractArxivId(value), [value]);
  const invalid = touched && !parsedId;

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    setTouched(true);
    if (!parsedId) return;
    router.push(`/abs/${encodeURIComponent(parsedId)}`);
  }

  return (
    <main className="flex min-h-dvh flex-col">
      <SiteHeader current="home" />

      <div className="flex-1">
        <HeroScene />

        <section className="shell mt-10 grid items-end gap-x-16 gap-y-8 sm:mt-14 lg:grid-cols-[minmax(0,1.62fr)_minmax(0,1fr)]">
          <h1 className="display text-[clamp(44px,5.9vw,86px)]">
            Paste a paper. <br className="hidden sm:block" />
            Watch it explained.
          </h1>

          <div className="lg:pb-3">
            <p className="max-w-[40ch] text-[17px] leading-relaxed text-copy">
              A short narrated animation for every key idea in an arXiv paper.
            </p>

            <form onSubmit={onSubmit} noValidate className="mt-6 flex flex-col gap-3 sm:flex-row">
              <label htmlFor={fieldId} className="sr-only">
                arXiv link or ID
              </label>
              <input
                id={fieldId}
                type="text"
                inputMode="url"
                autoComplete="off"
                autoCapitalize="none"
                autoCorrect="off"
                spellCheck={false}
                placeholder="arxiv.org/abs/1706.03762"
                value={value}
                onChange={(e) => {
                  setValue(e.target.value);
                  setTouched(false);
                }}
                aria-invalid={invalid || undefined}
                aria-describedby={hintId}
                className="field sm:flex-1"
              />
              <button type="submit" className="btn btn-primary min-h-12">
                Visualize paper
              </button>
            </form>

            <p id={hintId} aria-live="polite" className="mt-3 min-h-[1.5rem] text-[15px] text-quiet">
              {invalid ? (
                <span className="text-red">
                  {value.trim()
                    ? "That isn’t an arXiv link or ID."
                    : "Paste an arXiv link or ID."}
                </span>
              ) : parsedId && value.trim() !== parsedId ? (
                <>
                  Found arXiv <span className="tabular text-ink">{parsedId}</span>.
                </>
              ) : (
                <>
                  Or add <span className="text-blue">isual</span> after arxiv in any paper link.
                </>
              )}
            </p>
          </div>
        </section>

        <section aria-labelledby="ready" className="shell mt-20 sm:mt-28">
          <div className="flex items-baseline justify-between gap-6">
            <h2 id="ready" className="display text-[clamp(28px,3.2vw,40px)]">
              Ready to watch
            </h2>
            <Link href="/explore" prefetch={false} className="link text-[15px]">
              All papers
            </Link>
          </div>

          <ul className="mt-5 sm:mt-7">
            {FEATURED.map((paper) => (
              <li key={paper.id} className="rule">
                <Link
                  href={`/abs/${paper.id}`}
                  prefetch={false}
                  className="group grid grid-cols-[104px_minmax(0,1fr)] items-center gap-x-4 py-4 sm:grid-cols-[176px_minmax(0,1fr)_auto] sm:gap-x-8 sm:py-5"
                >
                  {/* Plain <img>: three 5 KB stills do not need the image optimizer. */}
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img
                    src={paper.still}
                    alt=""
                    width={480}
                    height={270}
                    loading="lazy"
                    className="aspect-video w-full opacity-80 transition-opacity group-hover:opacity-100"
                  />
                  <div className="min-w-0">
                    <h3 className="title text-[clamp(19px,2.3vw,27px)] underline decoration-transparent decoration-1 underline-offset-[5px] transition-colors group-hover:text-white group-hover:decoration-blue">
                      {paper.title}
                    </h3>
                    <p className="mt-1 text-[15px] text-quiet">{paper.byline}</p>
                    <p className="tabular mt-0.5 text-[15px] text-faint sm:hidden">
                      {plural(paper.animations, "animation")}, {paper.minutes} min
                    </p>
                  </div>
                  <p className="tabular hidden text-right text-[15px] leading-snug text-quiet sm:block">
                    {plural(paper.animations, "animation")}
                    <br />
                    {paper.minutes} min
                  </p>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      </div>

      <SiteFooter />
    </main>
  );
}

/**
 * One real animation, playing silently across the top of the page. The video
 * has a pure black background, so on a black page it needs no frame: only the
 * drawing shows. Its lower quarter is empty in this scene and is cropped off.
 *
 * Autoplay is skipped for people who ask for reduced motion, and there is
 * always a pause button.
 */
function HeroScene() {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);

  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    v.muted = true;
    v.play().catch(() => {
      // Autoplay refused (data saver, low power): the poster and the play
      // button are already there.
    });
  }, []);

  function toggle() {
    const v = videoRef.current;
    if (!v) return;
    if (v.paused) void v.play().catch(() => {});
    else v.pause();
  }

  return (
    <section aria-label="Sample animation" className="fade-in">
      <div className="hero-scene">
        <video
          ref={videoRef}
          src={HERO_SCENE.src}
          poster={HERO_SCENE.poster}
          muted
          loop
          playsInline
          preload="metadata"
          aria-label={`Animation: ${HERO_SCENE.section}`}
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onLoadedMetadata={(e) => setDuration(e.currentTarget.duration || 0)}
          onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
        />
      </div>

      <div className="shell mt-2 flex items-center gap-3 text-[15px] sm:mt-3">
        <button
          type="button"
          onClick={toggle}
          aria-label={playing ? "Pause animation" : "Play animation"}
          className="icon-btn -ml-2 text-ink"
        >
          {playing ? <PauseIcon /> : <PlayIcon className="translate-x-px" />}
        </button>
        <p className="min-w-0 truncate text-quiet">
          <span className="hidden sm:inline">
            <span className="text-ink">{HERO_SCENE.section}</span>, from{" "}
          </span>
          <Link href={`/abs/${HERO_SCENE.paperId}`} prefetch={false} className="link">
            {HERO_SCENE.paperTitle}
          </Link>
        </p>
        {duration > 0 && (
          <p className="tabular ml-auto hidden shrink-0 text-quiet sm:block">
            {formatClock(time)} of {formatClock(duration)}
          </p>
        )}
      </div>
    </section>
  );
}
