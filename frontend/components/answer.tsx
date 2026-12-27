"use client";

import { createContext, useContext, type ComponentProps, type ReactNode } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Citation } from "@/lib/api";
import { linkCitations } from "@/lib/history";

const LINK = "#cite-";

type Cited = {
  citations: Record<number, Citation>;
  shown: Citation | null;
  onShow: (citation: Citation) => void;
};

const CitedContext = createContext<Cited | null>(null);

/**
 * Draw Markdown that an uploaded file can influence. It may not load images or offer
 * links, because those could send what is on the page to another website.
 */
export function SafeMarkdown({ children }: { children: string }) {
  return (
    <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]} components={COMPONENTS}>
      {children}
    </Markdown>
  );
}

// Defined once. A new function on every update would replace the buttons while the answer
// is streaming, and a click in progress would be lost.
const COMPONENTS = { a: Link };

function Link({ href, children }: ComponentProps<"a">): ReactNode {
  const cited = useContext(CitedContext);
  if (!cited || !href?.startsWith(LINK)) return children;
  const number = href.slice(LINK.length);
  const citation = cited.citations[Number(number)];
  const isShown = citation && citation === cited.shown;
  return (
    <button
      type="button"
      disabled={!citation}
      aria-label={`Show source ${number}`}
      className={`mx-0.5 rounded px-1.5 text-xs font-medium ${isShown ? "bg-accent text-page" : "bg-accent-soft text-accent"}`}
      onClick={() => citation && cited.onShow(citation)}
    >
      {children}
    </button>
  );
}

export function Answer({ text, ...cited }: { text: string } & Cited) {
  return (
    <CitedContext value={cited}>
      <div className="answer leading-relaxed">
        <SafeMarkdown>{linkCitations(text)}</SafeMarkdown>
      </div>
    </CitedContext>
  );
}
