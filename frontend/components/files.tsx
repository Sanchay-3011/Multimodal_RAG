"use client";

import { contentUrl, type StoredFile } from "@/lib/api";
import { KINDS, kindOf, type Kind } from "@/lib/kinds";
import type { useFiles } from "@/lib/use-files";
import { KindIcon, PlusIcon, TrashIcon } from "./icons";

const STAGES: Record<string, string> = {
  transcribing: "Writing down what is said…",
  "extracting frames": "Looking for new scenes…",
  captioning: "Describing pictures…",
  indexing: "Adding it to the search…",
};

export function Files({
  workspace,
  store,
  onPick,
}: {
  workspace: string;
  store: ReturnType<typeof useFiles>;
  onPick: (kinds: Kind[]) => void;
}) {
  const { files, problem, uploads, remove } = store;
  const isEmpty = !files?.length && uploads.length === 0;
  return (
    <section aria-label="Files" className="flex flex-col gap-3">
      <h2 className="px-1 text-sm font-semibold text-muted">Files</h2>
      <button
        type="button"
        className={`well glass-button flex shrink-0 items-center gap-3 rounded-3xl px-4 py-3 ${isEmpty ? "flex-col py-5" : "justify-between"}`}
        onClick={() => onPick(KINDS)}
      >
        <span className="flex items-center gap-1.5 font-semibold">
          <PlusIcon /> Add files
        </span>
        <span className="flex -space-x-1.5">
          {KINDS.map((kind) => (
            <KindIcon key={kind.id} kind={kind.id} small />
          ))}
        </span>
        {isEmpty && (
          <span className="text-sm text-muted">or drop them anywhere on the page</span>
        )}
      </button>
      {problem && (
        <p role="alert" className="text-sm text-danger">
          {problem}
        </p>
      )}
      <ul className="flex flex-col gap-2">
        {uploads.map((item) => (
          <li key={item.key} className="well flex gap-3 rounded-2xl p-3 text-sm">
            <KindIcon kind={kindOf(item.name)} small />
            <div className="min-w-0 flex-1">
              <p className="truncate font-medium">{item.name}</p>
              {item.error ? (
                <p className="text-danger">{item.error}</p>
              ) : (
                <p className="text-muted">
                  {item.note ?? `Uploading ${Math.round(item.fraction * 100)}%`}
                </p>
              )}
              {!item.error && !item.note && (
                <progress value={item.fraction} aria-label={`Uploading ${item.name}`} />
              )}
            </div>
          </li>
        ))}
        {files?.map((file) => (
          <FileRow key={file.id} workspace={workspace} file={file} onDelete={() => remove(file)} />
        ))}
      </ul>
    </section>
  );
}

function size(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function typeName(type: string): string {
  if (type === "VARCHAR") return "text";
  if (/INT|DOUBLE|FLOAT|DECIMAL/.test(type)) return "number";
  if (type === "BOOLEAN") return "yes or no";
  if (type.startsWith("TIMESTAMP")) return "date and time";
  return type.toLowerCase();
}

function FileRow({
  workspace,
  file,
  onDelete,
}: {
  workspace: string;
  file: StoredFile;
  onDelete: () => void;
}) {
  const { state, error } = file.job;
  return (
    <li className="well flex gap-3 rounded-2xl p-3 text-sm">
      <KindIcon kind={kindOf(file.file_name)} small />
      <div className="min-w-0 flex-1">
      <div className="flex items-start justify-between gap-2">
        <a
          href={contentUrl(workspace, file.id)}
          target="_blank"
          rel="noreferrer"
          title={file.file_name}
          className="min-w-0 truncate font-medium hover:underline"
        >
          {file.file_name}
        </a>
        <button
          type="button"
          aria-label={`Delete ${file.file_name}`}
          className="-m-1.5 shrink-0 rounded-full p-2 text-muted hover:text-danger"
          onClick={onDelete}
        >
          <TrashIcon />
        </button>
      </div>
      <p className="text-muted">
        {state === "ready" && (
          <>
            <span className="text-accent">Ready</span> · {size(file.size_bytes)}
            {file.page_count ? ` · ${file.page_count} pages` : ""}
          </>
        )}
        {state === "queued" && "Waiting to be read"}
        {state === "processing" && (
          <span className="text-warn">{STAGES[file.job.stage ?? ""] ?? "Reading…"}</span>
        )}
        {state === "failed" && (
          <span className="text-danger">{error?.message ?? "This file could not be read."}</span>
        )}
      </p>
      {file.notes.map((note) => (
        <p key={note} className="text-warn">
          {note}
        </p>
      ))}
      {file.tables?.map((table) => (
        <details key={table.name} className="mt-1 text-muted">
          <summary className="cursor-pointer">
            {table.sheet ?? (table.page ? `Table on page ${table.page}` : "Table")}:{" "}
            {table.row_count.toLocaleString("en")} rows, {table.columns.length} columns
          </summary>
          <ul className="mt-1 ml-3">
            {table.columns.map((column) => (
              <li key={column.name}>
                <span className="text-ink">{column.original || column.name}</span>{" "}
                {typeName(column.type)}
                {column.note && <span className="text-warn"> ({column.note})</span>}
              </li>
            ))}
          </ul>
          {table.skipped_rows.length > 0 && (
            <div className="mt-1 ml-3">
              Left out, as titles, totals or notes:
              <ul className="ml-3">
                {table.skipped_rows.map((row, index) => (
                  <li key={index}>{row}</li>
                ))}
              </ul>
            </div>
          )}
        </details>
      ))}
      </div>
    </li>
  );
}
