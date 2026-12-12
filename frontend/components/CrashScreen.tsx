import Link from "next/link";
import { SiteHeader } from "@/components/SiteHeader";

/**
 * What both route error boundaries render. The message stays visible because
 * it is the one thing that helps track a crash down; everything else is the
 * same composition as the other state screens.
 */
export function CrashScreen({
  body,
  error,
  reset,
}: {
  body: string;
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="min-h-dvh">
      <SiteHeader />
      <div className="shell pb-16 pt-10 sm:pt-20">
        <h1 className="display max-w-[16ch] text-[clamp(40px,6.4vw,84px)]">
          This page hit an error.
        </h1>
        <p className="mt-6 max-w-[54ch] text-[17px] leading-relaxed text-copy">{body}</p>
        <pre className="mt-6 max-h-40 max-w-[72ch] overflow-auto whitespace-pre-wrap break-words rounded-md border border-rule px-4 py-3 text-sm text-quiet">
          {error.message}
          {error.digest ? `\n(digest ${error.digest})` : ""}
        </pre>
        <div className="mt-8 flex flex-wrap items-center gap-x-6 gap-y-4">
          <button type="button" onClick={reset} className="btn btn-primary">
            Try again
          </button>
          <Link href="/" prefetch={false} className="link text-[15px]">
            Back to the start
          </Link>
        </div>
      </div>
    </main>
  );
}
