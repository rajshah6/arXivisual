import { ReaderLoading } from "@/components/reader/ReaderLoading";
import { SiteHeader } from "@/components/SiteHeader";

/** Route-level fallback: the same empty reader the client shows while it fetches. */
export default function Loading() {
  return (
    <main className="min-h-dvh">
      <SiteHeader />
      <ReaderLoading />
    </main>
  );
}
