"use client";

import { useRef, useState, useSyncExternalStore, type DragEvent } from "react";
import type { Citation } from "@/lib/api";
import { accept, KINDS, type Kind } from "@/lib/kinds";
import { useFiles } from "@/lib/use-files";
import { Chat } from "./chat";
import { Evidence } from "./evidence";
import { Files } from "./files";
import { KindIcon } from "./icons";
import { Wallpaper } from "./wallpaper";

const KEY = "workspace";
const VALID = /^[A-Za-z0-9_-]{1,64}$/;
const DEFAULT = "default";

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
            {filesOpen ? "Hide files" : "Show files"}
          </button>
        </div>
        <Files workspace={workspace} store={store} onPick={pick} />
      </aside>
      <Chat workspace={workspace} shown={shown} onShow={setShown} onPick={pick} />
      {shown && <Evidence workspace={workspace} citation={shown} onClose={() => setShown(null)} />}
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
