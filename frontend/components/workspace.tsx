"use client";

import { useCallback, useRef, useState, useSyncExternalStore, type DragEvent } from "react";
import type { ChatSummary, Citation } from "@/lib/api";
import { accept, KINDS, type Kind } from "@/lib/kinds";
import { useChats } from "@/lib/use-chats";
import { useFiles } from "@/lib/use-files";
import { Chat, stopAnswer } from "./chat";
import { Chats } from "./chats";
import { Evidence } from "./evidence";
import { Files } from "./files";
import { KindIcon, NewChatIcon } from "./icons";
import { Wallpaper } from "./wallpaper";

const KEY = "workspace";
const VALID = /^[A-Za-z0-9_-]{1,64}$/;
const DEFAULT = "default";

type OpenChat = { id: string; saved: boolean };

const newChat = (): OpenChat => ({ id: crypto.randomUUID(), saved: false });

/** The address names the open chat, so that reloading the page keeps it open. */
function chatFromAddress(): OpenChat {
  const id = new URLSearchParams(window.location.search).get("chat");
  return id ? { id, saved: true } : newChat();
}

function showInAddress(id: string | null) {
  window.history.replaceState(null, "", id ? `?chat=${encodeURIComponent(id)}` : window.location.pathname);
}

function subscribe(onChange: () => void) {
  window.addEventListener("storage", onChange);
  return () => window.removeEventListener("storage", onChange);
}

function stored(): string {
  const name = localStorage.getItem(KEY) ?? "";
  return VALID.test(name) ? name : DEFAULT;
}

export function Workspace() {
  const workspace = useSyncExternalStore(subscribe, stored, () => null);
  // The server doesn't know which workspace this browser had open.
  if (workspace === null) return null;
  return <Open key={workspace} workspace={workspace} />;
}

function Open({ workspace }: { workspace: string }) {
  const [shown, setShown] = useState<Citation | null>(null);
  const [filesOpen, setFilesOpen] = useState(false);
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const store = useFiles(workspace);
  const [chat, setChat] = useState(chatFromAddress);
  const current = useRef(chat.id);
  const { chats, problem, refresh, remove } = useChats(workspace);

  const open = useCallback((next: OpenChat) => {
    showInAddress(next.saved ? next.id : null);
    current.current = next.id;
    setChat(next);
    setShown(null);
    setFilesOpen(false);
  }, []);
  const startNew = useCallback(() => open(newChat()), [open]);

  function onSaved() {
    void refresh();
    // An answer may arrive after another chat was opened.
    if (current.current === chat.id) showInAddress(chat.id);
  }

  async function removeChat(old: ChatSummary) {
    if (!(await remove(old))) return;
    stopAnswer(old.id);
    if (old.id === chat.id) startNew();
  }

  function pick(kinds: Kind[]) {
    if (!picker.current) return;
    picker.current.accept = accept(kinds);
    picker.current.click();
  }

  function add(files: FileList | null) {
    if (!files?.length) return;
    setFilesOpen(true); // on a phone, the list with the progress is folded away
    void store.add(files);
  }

  function drag(event: DragEvent, over: boolean) {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault(); // or the browser would leave the page and open the file
    setDragging(over);
  }

  return (
    <div
      className="isolate flex h-dvh flex-col gap-3 p-3 md:flex-row"
      onDragOver={(event) => drag(event, true)}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) drag(event, false);
      }}
      onDrop={(event) => {
        drag(event, false);
        add(event.dataTransfer.files);
      }}
    >
      <Wallpaper />
      <input
        ref={picker}
        type="file"
        multiple
        hidden
        onChange={(event) => {
          add(event.target.files);
          event.target.value = "";
        }}
      />
      <aside
        className={`${filesOpen ? "max-h-[60dvh]" : "max-h-14"} glass flex shrink-0 flex-col overflow-hidden rounded-[28px] md:max-h-none md:w-80`}
      >
        <div className="flex h-14 shrink-0 items-center justify-between px-5">
          <WorkspaceName name={workspace} />
          <button
            type="button"
            className="text-sm text-accent md:hidden"
            aria-expanded={filesOpen}
            onClick={() => setFilesOpen(!filesOpen)}
          >
            {filesOpen ? "Close" : "Chats and files"}
          </button>
        </div>
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 pb-4">
          <button
            type="button"
            className="tinted glass-button flex h-11 shrink-0 items-center justify-center gap-2 rounded-full font-semibold"
            onClick={startNew}
          >
            <NewChatIcon /> New chat
          </button>
          <Chats
            chats={chats}
            problem={problem}
            current={chat.id}
            onOpen={(id) => id !== chat.id && open({ id, saved: true })}
            onDelete={(old) => void removeChat(old)}
          />
        <Files workspace={workspace} store={store} onPick={pick} />
        </div>
      </aside>
      <Chat
        key={chat.id}
        workspace={workspace}
        id={chat.id}
        saved={chat.saved}
        files={store.files}
        isEmpty={store.files?.length === 0 && store.uploads.every((item) => item.error)}
        shown={shown}
        onShow={setShown}
        onPick={pick}
        onSaved={onSaved}
        onMissing={startNew}
      />
      {shown && <Evidence workspace={workspace} citation={shown} files={store.files} onClose={() => setShown(null)} />}
      {dragging && <DropHint />}
    </div>
  );
}

function DropHint() {
  return (
    <div className="pointer-events-none fixed inset-0 z-20 grid place-items-center p-6">
      <div className="glass flex flex-col items-center gap-4 rounded-[36px] px-12 py-10 text-center">
        <span className="flex gap-2">
          {KINDS.map((kind) => (
            <KindIcon key={kind.id} kind={kind.id} />
          ))}
        </span>
        <p className="text-2xl font-semibold">Drop to add</p>
      </div>
    </div>
  );
}

function WorkspaceName({ name }: { name: string }) {
  const [draft, setDraft] = useState(name);

  function apply() {
    const next = draft.trim().replace(/\s+/g, "-");
    if (!VALID.test(next)) return setDraft(name);
    localStorage.setItem(KEY, next);
    // The browser only tells other tabs about the change, so tell this one too.
    window.dispatchEvent(new StorageEvent("storage"));
    setDraft(next);
  }

  return (
    <label className="flex min-w-0 items-baseline gap-2 text-sm">
      <span className="text-muted">Workspace</span>
      <input
        value={draft}
        maxLength={64}
        spellCheck={false}
        className="w-36 min-w-0 rounded-lg border border-transparent bg-transparent px-1.5 py-1 font-semibold hover:border-line"
        onChange={(event) => setDraft(event.target.value)}
        onBlur={apply}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
        }}
      />
    </label>
  );
}
