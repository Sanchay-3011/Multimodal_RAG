"use client";

import { useEffect, useRef, useState } from "react";
import type { StoredFile } from "@/lib/api";
import { kindOf } from "@/lib/kinds";
import { ChevronIcon, KindIcon } from "./icons";

/** Choose which files to answer from. Nothing chosen means all of them. */
export function FilePicker({
  files,
  chosen,
  onChange,
}: {
  files: StoredFile[];
  chosen: string[];
  onChange: (chosen: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!box.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [open]);

  const only = chosen.length === 1 && files.find((file) => file.id === chosen[0]);
  const label = only ? only.file_name : chosen.length ? `${chosen.length} files` : "All files";

  return (
    <div
      ref={box}
      className="min-w-0"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        setOpen(false);
        button.current?.focus();
      }}
    >
      <button
        ref={button}
        type="button"
        aria-expanded={open}
        disabled={files.length === 0}
        className="well glass-button flex h-11 max-w-full items-center gap-2 rounded-full pr-3 pl-4 text-sm"
        onClick={() => setOpen(!open)}
      >
        <span className="text-muted">Answer from</span>
        <span className="truncate font-semibold">{label}</span>
        <ChevronIcon />
      </button>
      {open && (
        <fieldset className="menu absolute bottom-full left-0 mb-2 flex max-h-[min(24rem,50dvh)] w-full max-w-md flex-col overflow-y-auto rounded-3xl p-2">
          <legend className="sr-only">Answer from these files</legend>
          <label className="menu-row">
            <input
              type="checkbox"
              checked={chosen.length === 0}
              onChange={() => onChange([])}
            />
            <span className="font-semibold">All files</span>
          </label>
          {files.map((file) => {
            const ready = file.job.state === "ready";
            return (
              <label key={file.id} className="menu-row">
                <input
                  type="checkbox"
                  disabled={!ready}
                  checked={chosen.includes(file.id)}
                  onChange={(event) =>
                    onChange(
                      event.target.checked
                        ? [...chosen, file.id]
                        : chosen.filter((id) => id !== file.id),
                    )
                  }
                />
                <KindIcon kind={kindOf(file.file_name)} small />
                <span className="min-w-0">
                  <span className="block truncate">{file.file_name}</span>
                  {!ready && (
                    <span className="block text-sm text-muted">
                      {file.job.state === "failed" ? "Could not be read" : "Still being read"}
                    </span>
                  )}
                </span>
              </label>
            );
          })}
        </fieldset>
      )}
    </div>
  );
}
