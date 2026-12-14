"use client";

import { useId, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { extractArxivId } from "@/lib/arxiv-id";
import { FEATURED } from "@/lib/featured";
import { plural } from "@/lib/format";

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
