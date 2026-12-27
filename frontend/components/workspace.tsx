"use client";

import { useState, useSyncExternalStore } from "react";
import type { Citation } from "@/lib/api";
import { Chat } from "./chat";
import { Evidence } from "./evidence";
import { Files } from "./files";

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

  return (
    <div className="flex h-dvh flex-col md:flex-row">
      <aside
        className={`${filesOpen ? "max-h-[60dvh]" : "max-h-14"} flex shrink-0 flex-col overflow-hidden border-b border-line bg-panel md:max-h-none md:w-80 md:border-r md:border-b-0`}
      >
        <div className="flex h-14 shrink-0 items-center justify-between px-4">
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
        <Files workspace={workspace} />
      </aside>
      <Chat workspace={workspace} shown={shown} onShow={setShown} />
      {shown && <Evidence workspace={workspace} citation={shown} onClose={() => setShown(null)} />}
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
        className="w-36 min-w-0 rounded border border-transparent bg-transparent px-1 font-medium hover:border-line"
        onChange={(event) => setDraft(event.target.value)}
        onBlur={apply}
        onKeyDown={(event) => {
          if (event.key === "Enter") event.currentTarget.blur();
        }}
      />
    </label>
  );
}
