/**
 * The shape the reader renders, built from the API's Paper.
 *
 * A paper is a short film with chapters. Each section is a chapter; each
 * rendered visualization in it is a scene. The timeline under the stage is a
 * flat list of "stops": one per scene, plus one for every chapter that has no
 * scene (text only, or still rendering), so nothing in the paper is
 * unreachable from the scrubber.
 */
import type { Paper } from "./types";

export type Scene = {
  url: string;
  vizId: string;
  /** What the animation shows, as the pipeline named it. May be empty. */
  concept: string;
};

export type Chapter = {
  id: string;
  /** 1-based position in the paper. */
  number: number;
  title: string;
  /** Markdown: the summary when there is one, with stray equations appended. */
  body: string;
  scenes: Scene[];
};

export type Stop = {
  key: string;
  chapter: Chapter;
  /** Null for a chapter with nothing to play. */
  scene: Scene | null;
};

// Merge equations that the summary references but does not inline.
function mergeContentWithEquations(content: string, equations?: string[]): string {
  if (!equations || equations.length === 0) return content;

  const normalizedContent = content.replace(/\s+/g, "");
  const missing = equations.filter((eq) => {
    const normalizedEq = eq.replace(/\s+/g, "");
    return normalizedEq !== "" && !normalizedContent.includes(normalizedEq);
  });
  if (missing.length === 0) return content;

  const blocks = missing
    .map((eq) => {
      const trimmed = eq.trim();
      if (trimmed.startsWith("$$") && trimmed.endsWith("$$")) return trimmed;
      if (trimmed.startsWith("$") && trimmed.endsWith("$")) return `$${trimmed}$`;
      return `$$${trimmed}$$`;
    })
    .join("\n\n");

  return `${content}\n\n${blocks}`;
}

export function buildChapters(paper: Paper): Chapter[] {
  return [...paper.sections]
    .sort((a, b) => a.order_index - b.order_index)
    .map((s, i) => {
      // Every complete visualization for the section, newest first; older API
      // responses only carry the single legacy video_url.
      const scenes: Scene[] =
        s.videos && s.videos.length > 0
          ? s.videos.map((v) => ({ url: v.video_url, vizId: v.viz_id, concept: v.concept ?? "" }))
          : s.video_url
            ? [{ url: s.video_url, vizId: s.viz_id ?? "", concept: "" }]
            : [];
      return {
        id: s.id,
        number: i + 1,
        title: s.title,
        body: mergeContentWithEquations(s.summary || s.content, s.equations),
        scenes,
      };
    });
}

export function buildStops(chapters: Chapter[]): Stop[] {
  return chapters.flatMap((chapter): Stop[] =>
    chapter.scenes.length > 0
      ? chapter.scenes.map((scene) => ({ key: `${chapter.id}|${scene.url}`, chapter, scene }))
      : [{ key: `${chapter.id}|text`, chapter, scene: null }],
  );
}

/**
 * Where a remembered stop key lands in the current list. Videos arrive while
 * someone is reading (a text-only stop becomes a scene), so an exact miss
 * falls back to the same chapter before giving up and returning the start.
 */
export function resolveStopIndex(stops: Stop[], key: string | null): number {
  if (key === null || stops.length === 0) return 0;
  const exact = stops.findIndex((s) => s.key === key);
  if (exact !== -1) return exact;
  const chapterId = key.slice(0, key.lastIndexOf("|"));
  const sameChapter = stops.findIndex((s) => s.chapter.id === chapterId);
  return sameChapter === -1 ? 0 : sameChapter;
}
