import Link from "next/link";
import { SiteFeedback } from "@/components/SiteFeedback";

export function SiteFooter() {
  return (
    <footer className="shell mt-24 pb-10">
      <div className="rule flex flex-col gap-4 pt-6 text-sm text-quiet sm:flex-row sm:items-start sm:justify-between sm:gap-10">
        <p>
          Independent of arXiv. Animated with{" "}
          <a href="https://www.manim.community" target="_blank" rel="noreferrer" className="link">
            Manim
          </a>
          .{" "}
          <Link href="/privacy" prefetch={false} className="link">
            Privacy
          </Link>
        </p>
        <SiteFeedback />
      </div>
    </footer>
  );
}
