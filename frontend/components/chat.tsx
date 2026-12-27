"use client";

import { useEffect, useRef, useState } from "react";
import { ask, type AnswerStatus, type Citation, type SourceKind } from "@/lib/api";
import { toHistory } from "@/lib/history";
import { Answer } from "./answer";

type Item = {
  id: string;
  question: string;
  text: string;
  status: AnswerStatus | "working" | "failed" | "stopped";
  citations: Record<number, Citation>;
  error?: string;
};

const SOURCES: [SourceKind, string][] = [
  ["auto", "All files"],
  ["documents", "Documents only"],
  ["tables", "Tables only"],
];

export function Chat({
  workspace,
  shown,
  onShow,
}: {
  workspace: string;
  shown: Citation | null;
  onShow: (citation: Citation) => void;
}) {
  const [items, setItems] = useState<Item[]>([]);
  const [draft, setDraft] = useState("");
  const [source, setSource] = useState<SourceKind>("auto");
  const running = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const working = items.at(-1)?.status === "working";

  useEffect(() => () => running.current?.abort(), []);
  useEffect(() => {
    // Braces matter: Chrome returns a promise here, which React would call as a cleanup.
    void end.current?.scrollIntoView({ block: "end" });
  }, [items.length]);

  async function send() {
    const question = draft.trim();
    if (!question || working) return;
    const id = crypto.randomUUID();
    const change = (update: (item: Item) => Partial<Item>) =>
      setItems((all) =>
        all.map((item) => (item.id === id ? { ...item, ...update(item) } : item)),
      );
    const history = toHistory(items);
    setItems([...items, { id, question, text: "", status: "working", citations: {} }]);
    setDraft("");
    const controller = new AbortController();
    running.current = controller;
    try {
      for await (const { event, data } of ask(
        workspace,
        question,
        source,
        history,
        controller.signal,
      )) {
        if (event === "text") change((item) => ({ text: item.text + data.text }));
        if (event === "citation")
          change((item) => ({ citations: { ...item.citations, [data.number]: data } }));
        if (event === "done") change(() => ({ status: data.status }));
        if (event === "error") change(() => ({ status: "failed", error: data.message }));
      }
      // A stream that ends without a result was cut off, so don't show it as an answer.
      change((item) =>
        item.status === "working"
          ? { status: "failed", error: "The answer was cut off. Try again." }
          : {},
      );
    } catch (error) {
      if (controller.signal.aborted) change(() => ({ status: "stopped" }));
      else change(() => ({ status: "failed", error: (error as Error).message }));
    }
  }

  return (
    <main className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto px-4">
        <div className="mx-auto flex max-w-3xl flex-col gap-8 py-8">
          {items.length === 0 && (
            <div className="pt-[18dvh]">
              <h1 className="text-2xl font-semibold">Ask your files</h1>
              <p className="mt-2 max-w-prose text-muted">
                Every answer shows where it came from. Select a number in an answer to see the
                passage, image or query behind it.
              </p>
            </div>
          )}
          {items.map((item) => (
            <article key={item.id} className="flex flex-col gap-3">
              <h2 className="font-semibold whitespace-pre-wrap">{item.question}</h2>
              {item.text && (
                <Answer
                  text={item.text}
                  citations={item.citations}
                  shown={shown}
                  onShow={onShow}
                />
              )}
              <Status item={item} />
            </article>
          ))}
          <div ref={end} />
        </div>
      </div>
      <form
        className="border-t border-line bg-panel px-4 py-3"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <div className="mx-auto flex max-w-3xl flex-col gap-2">
          <textarea
            value={draft}
            rows={2}
            maxLength={2000}
            aria-label="Question"
            placeholder="Ask a question about your files"
            className="w-full resize-none rounded-lg border border-line bg-page px-3 py-2"
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void send();
              }
            }}
          />
          <div className="flex items-center justify-between gap-3">
            <select
              value={source}
              aria-label="Where to look"
              className="rounded border border-line bg-panel px-2 py-1.5 text-sm"
              onChange={(event) => setSource(event.target.value as SourceKind)}
            >
              {SOURCES.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
            {working ? (
              <button
                type="button"
                className="rounded-lg border border-line px-4 py-1.5 text-sm font-medium"
                onClick={() => running.current?.abort()}
              >
                Stop
              </button>
            ) : (
              <button
                type="submit"
                disabled={!draft.trim()}
                className="rounded-lg bg-accent px-4 py-1.5 text-sm font-medium text-page disabled:opacity-50"
              >
                Ask
              </button>
            )}
          </div>
        </div>
      </form>
    </main>
  );
}

function Status({ item }: { item: Item }) {
  if (item.status === "working")
    return (
      <p role="status" className="text-sm text-muted">
        {item.text ? "Writing…" : "Looking through your files…"}
      </p>
    );
  if (item.status === "failed")
    return (
      <p role="alert" className="text-sm text-danger">
        {item.error}
      </p>
    );
  if (item.status === "stopped") return <p className="text-sm text-muted">Stopped.</p>;
  if (item.status === "unsupported")
    return (
      <p role="alert" className="text-sm text-warn">
        This answer doesn&apos;t point to a source in your files, so don&apos;t rely on it.
      </p>
    );
  return null;
}
