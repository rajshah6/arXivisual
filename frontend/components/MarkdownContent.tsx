"use client";

import { memo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkMath from "remark-math";
import rehypeKatex from "rehype-katex";
import "katex/dist/katex.min.css";

// All display normalization (small-caps repair, TeX wrapping, fence repair,
// currency escaping, \[ \] / \( \) delimiters) happens in the backend at
// ingest AND read time (ingestion/text_normalize.py) — one owner, no drift.
type MarkdownContentProps = {
  content: string;
  className?: string;
};

// Hoisted: a new object literal per render defeated react-markdown's own
// memoisation, and this component used to re-run the whole
// remark → rehype → KaTeX pipeline on every unrelated state change (the 2s
// status poll re-parsed every mounted card while the reader scrolled).
// Typography lives in globals.css (.prose-paper) so section text, abstracts
// and equations are styled in one place; only links need a component, to open
// in a new tab.
const MARKDOWN_COMPONENTS: Components = {
  a: ({ children, href }) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  ),
};

export const MarkdownContent = memo(function MarkdownContent({
  content,
  className = "",
}: MarkdownContentProps) {

  return (
    <div className={`prose-paper ${className}`}>
      <ReactMarkdown
        remarkPlugins={[remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={MARKDOWN_COMPONENTS}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
});
