"use client";

import { useEffect, useRef, useState } from "react";
import {
  ask,
  getTurns,
  type Citation,
  type SavedTurn,
  type StoredFile,
  type TurnStatus,
} from "@/lib/api";
import { toHistory } from "@/lib/history";
import type { Kind } from "@/lib/kinds";
import { Answer } from "./answer";
import { SendIcon, StopIcon } from "./icons";
import { FilePicker } from "./picker";
import { Ready, Welcome } from "./welcome";

const POLL_MS = 1500;

type Item = {
  id: string;
  question: string;
  text: string;
  status: TurnStatus;
  citations: Record<number, Citation>;
  error?: string;
};

// Answers go on while another chat is open, so what stops them can't live in the component.
const running = new Map<string, AbortController>();

export const stopAnswer = (chatId: string) => running.get(chatId)?.abort();

function toItem(turn: SavedTurn): Item {
  const citations = Object.fromEntries(turn.citations.map((item) => [item.number, item]));
  return { ...turn, citations, error: turn.error ?? undefined };
}

export function Chat({
  workspace,
  id: chatId,
  saved,
  files,
  isEmpty,
  shown,
  onShow,
  onPick,
  onSaved,
  onMissing,
}: {
  workspace: string;
  id: string;
  saved: boolean; // whether there are turns to load
  files: StoredFile[] | null;
  isEmpty: boolean; // nothing was added yet
  shown: Citation | null;
  onShow: (citation: Citation) => void;
  onPick: (kinds: Kind[]) => void;
  onSaved: () => void;
  onMissing: () => void;
}) {
  const [items, setItems] = useState<Item[] | null>(saved ? null : []);
  const [problem, setProblem] = useState("");
  const [draft, setDraft] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const [isLocal, setIsLocal] = useState(false); // this view receives the answer itself
  const end = useRef<HTMLDivElement>(null);
  const working = items?.at(-1)?.status === "working";
  const isStarted = items === null || items.length > 0;
  // A chosen file may have been deleted since.
  const chosen = files
    ? picked.filter((id) => files.some((file) => file.id === id && file.job.state === "ready"))
    : picked;

  // Load a saved chat, and look again while its answer is still being written.
  const mustLoad = items === null || (working && !isLocal);
  useEffect(() => {
    if (!mustLoad) return;
    let isGone = false;
    const load = () =>
      getTurns(workspace, chatId).then(
        (turns) => {
          if (isGone) return;
          setItems(turns.map(toItem));
          setPicked(turns.at(-1)?.file_ids ?? []);
          setProblem("");
        },
        (error: Error & { status?: number }) => {
          if (isGone) return;
          if (error.status === 404) onMissing();
          else setProblem(error.message);
        },
      );
    void load();
    const timer = setInterval(() => void load(), POLL_MS);
    return () => {
      isGone = true;
      clearInterval(timer);
    };
  }, [mustLoad, workspace, chatId, onMissing]);

  const count = items?.length ?? 0;
  useEffect(() => {
    // Braces matter: Chrome returns a promise here, which React would call as a cleanup.
    if (count) void end.current?.scrollIntoView({ block: "end" });
  }, [count]);

  async function send(text = draft) {
    const question = text.trim();
    if (!question || working || !items) return;
    const id = crypto.randomUUID();
    const change = (update: (item: Item) => Partial<Item>) =>
      setItems((all) =>
        (all ?? []).map((item) => (item.id === id ? { ...item, ...update(item) } : item)),
      );
    const history = toHistory(items);
    setItems([...items, { id, question, text: "", status: "working", citations: {} }]);
    setIsLocal(true);
    setDraft("");
    const controller = new AbortController();
    running.set(chatId, controller);
    try {
      let isSaved = false;
      for await (const { event, data } of ask(
        workspace,
        question,
        chatId,
        chosen,
        history,
        controller.signal,
      )) {
        if (!isSaved) onSaved();
        isSaved = true;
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
    } finally {
      running.delete(chatId);
      setIsLocal(false);
      onSaved();
    }
  }

  return (
    <main className="relative min-h-0 min-w-0 flex-1">
      <div className="h-full overflow-y-auto px-1 md:px-4">
        <div
          className={`mx-auto flex min-h-full flex-col gap-6 pt-6 pb-44 ${isStarted ? "max-w-3xl" : "max-w-4xl"}`}
        >
          {!isStarted && files && isEmpty && <Welcome onPick={onPick} />}
          {!isStarted && files && !isEmpty && <Ready files={files} onAsk={(question) => void send(question)} />}
          {problem && (
            <p role="alert" className="text-danger">
              {problem}
            </p>
          )}
          {items?.map((item) => (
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
          <FilePicker files={files ?? []} chosen={chosen} onChange={setPicked} />
          {working ? (
            <button
              type="button"
              aria-label="Stop"
              className="well glass-button grid size-11 shrink-0 place-items-center rounded-full"
              onClick={() => stopAnswer(chatId)}
            >
              <StopIcon />
            </button>
          ) : (
            <button
              type="submit"
              aria-label="Ask"
              disabled={!draft.trim() || !items}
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
