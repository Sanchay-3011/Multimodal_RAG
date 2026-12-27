"use client";

import { useEffect, useRef, useState } from "react";
import { ask, type AnswerStatus, type Citation, type SourceKind } from "@/lib/api";
import { toHistory } from "@/lib/history";
import type { Kind } from "@/lib/kinds";
import { Answer } from "./answer";
import { SendIcon, StopIcon } from "./icons";
import { Welcome } from "./welcome";

type Item = {
  id: string;
  question: string;
  text: string;
  status: AnswerStatus | "working" | "failed" | "stopped";
  citations: Record<number, Citation>;
  error?: string;
};

const SOURCES: [SourceKind, string][] = [
  ["auto", "Everything"],
  ["documents", "Docs and media"],
  ["tables", "Tables"],
];

export function Chat({
  workspace,
  shown,
  onShow,
  onPick,
}: {
  workspace: string;
  shown: Citation | null;
  onShow: (citation: Citation) => void;
  onPick: (kinds: Kind[]) => void;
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
    <main className="relative min-h-0 min-w-0 flex-1">
      <div className="h-full overflow-y-auto px-1 md:px-4">
        <div
          className={`mx-auto flex min-h-full flex-col gap-6 pt-6 pb-44 ${items.length ? "max-w-3xl" : "max-w-4xl"}`}
        >
          {items.length === 0 && <Welcome onPick={onPick} />}
          {items.map((item) => (
            <article key={item.id} className="flex flex-col gap-3">
              <h2 className="tinted max-w-[85%] self-end rounded-3xl rounded-br-lg px-4 py-2.5 font-medium break-words whitespace-pre-wrap">
                {item.question}
              </h2>
              <div className="glass flex flex-col gap-3 self-start rounded-3xl rounded-bl-lg px-5 py-4">
              {item.text && (
                <Answer
                  text={item.text}
                  citations={item.citations}
                  shown={shown}
                  onShow={onShow}
                />
              )}
              <Status item={item} />
              </div>
            </article>
          ))}
          <div ref={end} className="scroll-mb-44" />
        </div>
      </div>
      <form
        className="glass absolute inset-x-0 bottom-0 mx-auto flex max-w-3xl flex-col gap-2 rounded-[28px] p-3"
        onSubmit={(event) => {
          event.preventDefault();
          void send();
        }}
      >
        <textarea
          value={draft}
          rows={2}
          maxLength={2000}
          aria-label="Question"
          placeholder="Ask about anything you added"
          className="w-full resize-none rounded-2xl bg-transparent px-3 py-1.5 text-[17px] outline-none"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void send();
            }
          }}
        />
        <div className="flex items-center justify-between gap-3">
          <fieldset className="well flex rounded-full p-1 text-[13px] md:text-sm">
            <legend className="sr-only">Where to look</legend>
            {SOURCES.map(([value, label]) => (
              <label key={value} className="segment">
                <input
                  type="radio"
                  name="source"
                  className="sr-only"
                  checked={source === value}
                  onChange={() => setSource(value)}
                />
                {label}
              </label>
            ))}
          </fieldset>
          {working ? (
            <button
              type="button"
              aria-label="Stop"
              className="well glass-button grid size-11 shrink-0 place-items-center rounded-full"
              onClick={() => running.current?.abort()}
            >
              <StopIcon />
            </button>
          ) : (
            <button
              type="submit"
              aria-label="Ask"
              disabled={!draft.trim()}
              className="tinted glass-button grid size-11 shrink-0 place-items-center rounded-full"
            >
              <SendIcon />
            </button>
          )}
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
