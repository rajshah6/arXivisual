import Link from "next/link";
import { GitHubIcon, LibraryIcon } from "@/components/icons";
import { Wordmark } from "@/components/Wordmark";

export const GITHUB_URL = "https://github.com/rajshah6/arXivisual";

/**
 * Wordmark and two links, the same on every page. On a paper the second link
 * is the original on arXiv, since that is where a reader wants to go next;
 * everywhere else it is the source code.
 */
export function SiteHeader({
  current,
  arxivUrl,
}: {
  current?: "home" | "papers";
  arxivUrl?: string;
}) {
  return (
    <header className="shell flex h-16 items-center justify-between gap-6">
      {/* prefetch={false} throughout: these are server-rendered routes and the
          default viewport prefetch costs a request per link per visit. */}
      <Link
        href="/"
        prefetch={false}
        aria-current={current === "home" ? "page" : undefined}
        className="-my-3 block py-3 text-white"
      >
        <Wordmark className="h-[22px] w-auto" />
      </Link>
      {/* The icon links are named by aria-label, with the same words as a
          hover tooltip. -m-3 p-3 grows each one to a 46px target without
          moving the glyph, so the gap between them is all target. */}
      <nav aria-label="Site" className="flex items-center gap-6 text-[15px]">
        <Link
          href="/explore"
          prefetch={false}
          aria-current={current === "papers" ? "page" : undefined}
          aria-label="All papers"
          title="All papers"
          className="nav-link -m-3 block p-3"
        >
          <LibraryIcon size={22} />
        </Link>
        {arxivUrl ? (
          <a href={arxivUrl} target="_blank" rel="noreferrer" className="nav-link">
            Original on arXiv
          </a>
        ) : (
          <a
            href={GITHUB_URL}
            target="_blank"
            rel="noreferrer"
            aria-label="GitHub"
            title="GitHub"
            className="nav-link -m-3 block p-3"
          >
            <GitHubIcon size={20} />
          </a>
        )}
      </nav>
    </header>
  );
}
