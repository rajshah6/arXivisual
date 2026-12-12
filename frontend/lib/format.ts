/** Small display formatters shared by the landing page, the list and the reader. */

/** m:ss for a playback position or a clip length. */
export function formatClock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

/** "Ashish Vaswani et al." — for list rows, where there is one line to spend. */
export function shortAuthors(authors: string[] | undefined): string {
  if (!authors || authors.length === 0) return "";
  if (authors.length === 1) return authors[0];
  if (authors.length === 2) return `${authors[0]} and ${authors[1]}`;
  return `${authors[0]} et al.`;
}

/** Up to four names, then a count: collaboration papers list hundreds. */
export function longAuthors(authors: string[] | undefined): string {
  if (!authors || authors.length === 0) return "";
  if (authors.length <= 4) {
    if (authors.length === 1) return authors[0];
    return `${authors.slice(0, -1).join(", ")} and ${authors[authors.length - 1]}`;
  }
  const rest = authors.length - 3;
  return `${authors.slice(0, 3).join(", ")} and ${rest} others`;
}

export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}
