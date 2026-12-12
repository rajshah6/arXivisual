"use client";

import Link from "next/link";
import { useCallback, useDeferredValue, useEffect, useId, useMemo, useState } from "react";
import { LoadingLine } from "@/components/LoadingLine";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { listPapers } from "@/lib/api";
import { track } from "@/lib/analytics";
import { arxivYear, baseArxivId, extractArxivId } from "@/lib/arxiv-id";
import { plural, shortAuthors } from "@/lib/format";
import type { PaperSummary } from "@/lib/types";

type ExploreState =
  | { type: "loading" }
  | { type: "empty" }
  | { type: "ready"; papers: PaperSummary[] }
  | { type: "error"; message: string };

/** Rows added per "Show more". The library is thousands of papers long;
 *  rendering all of them at once is neither fast nor useful. */
const PAGE_SIZE = 30;

type Row = { paper: PaperSummary; haystack: string; day: string };

/** "Today", "Yesterday", then the date; the year only once it is not this one. */
function dayLabel(iso: string, now: Date): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const daysAgo = Math.round((startOf(now) - startOf(d)) / 86_400_000);
  if (daysAgo === 0) return "Today";
  if (daysAgo === 1) return "Yesterday";
  return d.toLocaleDateString("en-US", {
    month: "long",
    day: "numeric",
    year: d.getFullYear() === now.getFullYear() ? undefined : "numeric",
  });
}

export default function ExplorePage() {
  const searchId = useId();
  const [state, setState] = useState<ExploreState>({ type: "loading" });
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(PAGE_SIZE);
  // The day "Today" and "Yesterday" are measured from. It moves on at local
  // midnight and when the tab comes back, so a page left open stays right.
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const refresh = () =>
      setNow((prev) => {
        const next = new Date();
        return next.toDateString() === prev.toDateString() ? prev : next;
      });
    let timer: number | undefined;
    const arm = () => {
      const t = new Date();
      const midnight = new Date(t.getFullYear(), t.getMonth(), t.getDate() + 1).getTime();
      timer = window.setTimeout(() => {
        refresh();
        arm();
      }, midnight - t.getTime() + 1000);
    };
    arm();
    const onVisible = () => {
      if (document.visibilityState === "visible") refresh();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);
  const deferredQuery = useDeferredValue(query);

  // setState only happens in the fetch's async callbacks, so the mount effect
  // never sets state synchronously (initial state is already "loading").
  const load = useCallback(() => {
    listPapers()
      .then((papers) => {
        if (papers.length === 0) {
          setState({ type: "empty" });
          return;
        }
        setState({ type: "ready", papers });
      })
      .catch((err: unknown) => {
        console.error("Error loading papers:", err);
        setState({
          type: "error",
          message: err instanceof Error ? err.message : "Failed to load papers",
        });
      });
  }, []);

  const retry = useCallback(() => {
    setState({ type: "loading" });
    load();
  }, [load]);

  useEffect(() => {
    load();
  }, [load]);

  // Papers with nothing playable and no job in flight are dead entries
  // (failed or stranded runs); listing them sends readers to empty pages.
  const rows: Row[] = useMemo(() => {
    if (state.type !== "ready") return [];
    // Newest first by the date the day headings show. The API orders by when
    // a paper was first added, which differs once a paper is processed again.
    const when = (p: PaperSummary) => new Date(p.processed_at).getTime() || 0;
    return state.papers
      .filter((p) => p.status !== "empty" && p.status !== "stale")
      .sort((a, b) => when(b) - when(a))
      .map((paper) => ({
        paper,
        haystack: `${paper.title} ${paper.authors.join(" ")} ${paper.paper_id}`.toLowerCase(),
        day: dayLabel(paper.processed_at, now),
      }));
  }, [state, now]);

  const terms = useMemo(
    () => deferredQuery.toLowerCase().split(/\s+/).filter(Boolean),
    [deferredQuery],
  );
  const searching = terms.length > 0;
  // A pasted link or a versioned id names one paper, listed under its base id.
  const typedId = searching ? extractArxivId(deferredQuery) : null;
  const matches = useMemo(() => {
    if (!searching) return rows;
    if (typedId) {
      const base = baseArxivId(typedId).toLowerCase();
      return rows.filter((r) => r.paper.paper_id.toLowerCase() === base);
    }
    return rows.filter((r) => terms.every((t) => r.haystack.includes(t)));
  }, [rows, terms, searching, typedId]);
  const shown = matches.slice(0, limit);
  // Someone searching for a paper that is not here yet most likely wants it
  // made: if what they typed is an arXiv id or link, the empty state offers
  // exactly that.

  return (
    <main className="flex min-h-dvh flex-col">
      <SiteHeader current="papers" />

      <div className="shell flex-1 pt-8 sm:pt-16">
        <div className="grid items-end gap-x-16 gap-y-6 lg:grid-cols-[minmax(0,1.62fr)_minmax(0,1fr)]">
          <h1 className="display text-[clamp(44px,6.4vw,88px)]">All papers</h1>
          {state.type === "ready" && (
            <div className="lg:pb-2">
              <label htmlFor={searchId} className="sr-only">
                Search papers
              </label>
              <input
                id={searchId}
                type="search"
                autoComplete="off"
                spellCheck={false}
                placeholder="Search by title, author or arXiv ID"
                value={query}
                onChange={(e) => {
                  setQuery(e.target.value);
                  setLimit(PAGE_SIZE);
                }}
                className="field"
              />
            </div>
          )}
        </div>

        {state.type === "loading" && <LoadingLine label="Loading papers" className="mt-12 sm:mt-16" />}

        {state.type === "error" && (
          <Message
            title="The list didn’t load."
            body={state.message}
            action={
              <button type="button" onClick={retry} className="btn btn-primary">
                Try again
              </button>
            }
          />
        )}

        {state.type === "empty" && (
          <Message
            title="No papers yet."
            body="Paste an arXiv link and yours will be the first."
            action={
              <Link href="/" prefetch={false} className="btn btn-primary">
                Visualize a paper
              </Link>
            }
          />
        )}

        {state.type === "ready" && (
          <>
            <p aria-live="polite" className="tabular mt-8 text-[15px] text-quiet sm:mt-12">
              {searching
                ? matches.length === 0
                  ? "No matches"
                  : plural(matches.length, "match", "matches")
                : plural(rows.length, "paper")}
            </p>

            {searching && matches.length === 0 && (
              <div className="mt-6 max-w-[54ch] text-[17px] leading-relaxed text-copy">
                {typedId ? (
                  <>
                    <p>
                      <span className="tabular text-white">{typedId}</span> hasn&apos;t been
                      animated yet.
                    </p>
                    <Link
                      href={`/abs/${encodeURIComponent(typedId)}`}
                      prefetch={false}
                      className="btn btn-primary mt-5"
                    >
                      Visualize paper
                    </Link>
                  </>
                ) : (
                  <p>Paste the paper&apos;s arXiv ID here to visualize it.</p>
                )}
              </div>
            )}

            <ol className="mt-2">
              {shown.map((row, i) => {
                const showDay = !searching && row.day !== "" && row.day !== shown[i - 1]?.day;
                return (
                  <li key={row.paper.paper_id}>
                    {showDay && (
                      <h2 className={`pb-2 text-[15px] font-semibold text-ink ${i === 0 ? "pt-6" : "pt-10"}`}>
                        {row.day}
                      </h2>
                    )}
                    <PaperRow paper={row.paper} position={i} />
                  </li>
                );
              })}
            </ol>

            {matches.length > shown.length && (
              <div className="rule flex flex-wrap items-center gap-x-6 gap-y-3 pt-6">
                <button
                  type="button"
                  onClick={() => setLimit((n) => n + PAGE_SIZE)}
                  className="btn btn-secondary"
                >
                  Show more papers
                </button>
                <p className="tabular text-[15px] text-quiet">
                  Showing {shown.length.toLocaleString("en-US")} of{" "}
                  {matches.length.toLocaleString("en-US")}
                </p>
              </div>
            )}
          </>
        )}
      </div>

      <SiteFooter />
    </main>
  );
}

function PaperRow({ paper, position }: { paper: PaperSummary; position: number }) {
  const byline = [shortAuthors(paper.authors), arxivYear(paper.paper_id)].filter(Boolean).join(", ");

  return (
    // prefetch={false}: each row entering the viewport otherwise fires two
    // RSC prefetches of the server-rendered paper route — ~300-1,300 extra
    // server requests per gallery visit (measured 313 for one scroll).
    <Link
      href={`/abs/${encodeURIComponent(paper.paper_id)}`}
      prefetch={false}
      onClick={() => track("paper_open", { arxiv_id: paper.paper_id, position })}
      className="group rule grid items-baseline gap-x-10 gap-y-1 py-4 sm:grid-cols-[minmax(0,1fr)_auto]"
    >
      <div className="min-w-0">
        <h3 className="title text-[clamp(19px,2vw,24px)] underline decoration-transparent decoration-1 underline-offset-[5px] transition-colors group-hover:text-white group-hover:decoration-blue">
          {paper.title}
        </h3>
        {byline && <p className="mt-1 text-[15px] text-quiet">{byline}</p>}
      </div>
      <p className="tabular text-[15px] text-faint sm:text-right sm:text-quiet">
        {paper.status === "processing" ? (
          <span className="inline-flex items-center gap-2 text-ink">
            <span aria-hidden className="h-2 w-2 rounded-full bg-yellow" />
            Rendering now
          </span>
        ) : (
          plural(paper.visualization_count, "animation")
        )}
      </p>
    </Link>
  );
}

function Message({
  title,
  body,
  action,
}: {
  title: string;
  body: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="mt-12 sm:mt-16">
      <h2 className="title text-[clamp(24px,3vw,34px)]">{title}</h2>
      <p className="mt-3 max-w-[54ch] text-[17px] leading-relaxed text-copy">{body}</p>
      {action && <div className="mt-6">{action}</div>}
    </div>
  );
}
