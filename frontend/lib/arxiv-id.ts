/**
 * arXiv id helpers shared by the server page (metadata) and the client
 * reader of /abs/[...id].
 */

const NEW_STYLE = /^\d{4}\.\d{4,5}(v\d+)?$/i; // 1706.03762, 2301.00002v3
const OLD_STYLE = /^[a-z-]+(\.[a-z]{2})?\/\d{7}(v\d+)?$/i; // hep-th/9901001

/**
 * Turn the catch-all route segments of /abs/[...id] back into an arXiv id.
 * Old-style ids contain a slash (hep-th/9901001), so the route is a catch-all
 * and the segments are re-joined; percent-encoding from the URL is undone.
 */
export function normalizeArxivId(segments: string[] | undefined): string {
  if (!segments || segments.length === 0) return "";
  const joined = segments.join("/");
  try {
    return decodeURIComponent(joined);
  } catch {
    return joined;
  }
}

/** Syntactically an arXiv id (new or old style, optional version suffix). */
export function isArxivId(id: string): boolean {
  return NEW_STYLE.test(id) || OLD_STYLE.test(id);
}

/** The id without a trailing version: the backend stores and serves papers
 *  under the base id, so every version of a URL is the same page. */
export function baseArxivId(id: string): string {
  return id.replace(/v\d+$/i, "");
}

/**
 * Year a paper was submitted, read off its id (2508.19236 -> 2025,
 * hep-th/9901001 -> 1999). arXiv ids have encoded YYMM since 1991, so this
 * needs no metadata request. Null when the id is not an arXiv id.
 */
export function arxivYear(id: string): number | null {
  const modern = /^(\d{2})\d{2}\.\d{4,5}/.exec(id);
  if (modern) return 2000 + Number(modern[1]);
  const legacy = /\/(\d{2})\d{5}/.exec(id);
  if (legacy) {
    const yy = Number(legacy[1]);
    return yy >= 91 ? 1900 + yy : 2000 + yy;
  }
  return null;
}

function decode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/**
 * Pull an arXiv id out of whatever was pasted on the landing page: a bare id,
 * or an abs/ or pdf/ link, with or without a version suffix. Null when
 * nothing id-shaped is there.
 */
export function extractArxivId(inputRaw: string): string | null {
  const input = inputRaw.trim();
  if (!input) return null;
  if (isArxivId(input)) return input;

  const abs = input.match(/arxiv\.org\/abs\/([^?\s#]+)/i);
  const pdf = input.match(/arxiv\.org\/pdf\/([^?\s#]+?)(?:\.pdf)?(?=$|[?#\s])/i);
  const captured = abs?.[1] ?? pdf?.[1];
  if (!captured) return null;

  const id = decode(captured).replace(/\/$/, "");
  return isArxivId(id) ? id : null;
}
