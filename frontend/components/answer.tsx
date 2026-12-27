import type { ReactNode } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Citation } from "@/lib/api";
import { linkCitations } from "@/lib/history";

const LINK = "#cite-";

/**
 * Draw Markdown that an uploaded file can influence. It may not load images or offer
 * links, because those could send what is on the page to another website.
 */
export function SafeMarkdown({
  children,
  link,
}: {
  children: string;
  link?: (href: string, label: ReactNode) => ReactNode;
}) {
  return (
    <Markdown
      remarkPlugins={[remarkGfm]}
      disallowedElements={["img"]}
      components={{
        a: ({ href, children: label }) => <>{link ? link(href ?? "", label) : label}</>,
      }}
    >
      {children}
    </Markdown>
  );
}

export function Answer({
  text,
  citations,
  shown,
  onShow,
}: {
  text: string;
  citations: Record<number, Citation>;
  shown: Citation | null;
  onShow: (citation: Citation) => void;
}) {
  function cite(href: string, label: ReactNode) {
    if (!href.startsWith(LINK)) return label;
    const number = href.slice(LINK.length);
    const citation = citations[Number(number)];
    const colours =
      citation && citation === shown ? "bg-accent text-page" : "bg-accent-soft text-accent";
    return (
      <button
        type="button"
        disabled={!citation}
        aria-label={`Show source ${number}`}
        className={`mx-0.5 rounded px-1.5 text-xs font-medium ${colours}`}
        onClick={() => citation && onShow(citation)}
      >
        {label}
      </button>
    );
  }

  return (
    <div className="answer leading-relaxed">
      <SafeMarkdown link={cite}>{linkCitations(text)}</SafeMarkdown>
    </div>
  );
}
