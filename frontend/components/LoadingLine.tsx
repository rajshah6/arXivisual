/**
 * The site's one loading indicator: a playhead running along an empty
 * timeline. It is the scene scrubber with nothing loaded yet, so the reader's
 * controls appear exactly where this was.
 */
export function LoadingLine({ label, className = "" }: { label: string; className?: string }) {
  return (
    <div role="status" className={className}>
      <div className="flex h-7 items-center">
        <div className="loading-line w-full">
          <span />
        </div>
      </div>
      <p className="mt-2 text-sm text-quiet">{label}</p>
    </div>
  );
}
