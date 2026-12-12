/**
 * The three papers on the landing page. They ship with the site (text in
 * lib/mock-data.ts, videos in public/videos/demo), so they open instantly and
 * work with the API down. Runtimes are the measured lengths of those files.
 */
import { arxivYear } from "./arxiv-id";
import { shortAuthors } from "./format";
import { getDemoPaper } from "./mock-data";

export type FeaturedPaper = {
  id: string;
  title: string;
  byline: string;
  animations: number;
  /** Total runtime, rounded to whole minutes. */
  minutes: number;
  /** 16:9 still from one of its animations. */
  still: string;
};

const RUNTIME_SECONDS: Record<string, number> = {
  "1706.03762": 253,
  "2005.14165": 233,
  "2303.08774": 168,
};

export const FEATURED: FeaturedPaper[] = Object.keys(RUNTIME_SECONDS).flatMap((id) => {
  const paper = getDemoPaper(id);
  if (!paper) return [];
  const year = arxivYear(id);
  return [
    {
      id,
      title: paper.title,
      byline: [shortAuthors(paper.authors), year].filter(Boolean).join(", "),
      animations: paper.sections.filter((s) => s.video_url).length,
      minutes: Math.round(RUNTIME_SECONDS[id] / 60),
      still: `/stills/${id}.webp`,
    },
  ];
});

/** The animation that plays across the top of the landing page. */
export const HERO_SCENE = {
  src: "/videos/demo/ScaledDotproductAttention.mp4",
  poster: "/stills/hero.jpg",
  paperId: "1706.03762",
  paperTitle: "Attention Is All You Need",
  section: "Scaled dot-product attention",
};
