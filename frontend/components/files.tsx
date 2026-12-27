"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { contentUrl, deleteFile, listFiles, uploadFile, type StoredFile } from "@/lib/api";

const POLL_MS = 2000;
const ACCEPT =
  ".pdf,.docx,.pptx,.html,.htm,.md,.txt,.csv,.xlsx,.json,.parquet,.png,.jpg,.jpeg,.webp,.gif,.mp4,.mov,.mkv,.webm,.mp3,.wav,.m4a,.flac,.ogg";

const STAGES: Record<string, string> = {
  transcribing: "Writing down what is said…",
  "extracting frames": "Looking for new scenes…",
  captioning: "Describing pictures…",
  indexing: "Adding it to the search…",
};

type Upload = { key: string; name: string; fraction: number; error?: string; note?: string };

export function Files({ workspace }: { workspace: string }) {
  const [files, setFiles] = useState<StoredFile[] | null>(null);
  const [problem, setProblem] = useState("");
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);

  const refresh = useCallback(
    () =>
      listFiles(workspace).then(
        (list) => {
          setFiles(list);
          setProblem("");
        },
        (error: Error) => setProblem(error.message),
      ),
    [workspace],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const working = files?.some((file) => ["queued", "processing"].includes(file.job.state));
  useEffect(() => {
    if (!working && !problem) return;
    const timer = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(timer);
  }, [working, problem, refresh]);

  async function add(list: FileList | null) {
    const chosen = Array.from(list ?? []).map((file) => ({ file, key: crypto.randomUUID() }));
    const change = (key: string, update: Partial<Upload>) =>
      setUploads((all) => all.map((item) => (item.key === key ? { ...item, ...update } : item)));
    setUploads((all) => [
      ...all.filter((item) => !item.error && !item.note),
      ...chosen.map(({ file, key }) => ({ key, name: file.name, fraction: 0 })),
    ]);
    for (const { file, key } of chosen) {
      try {
        const result = await uploadFile(workspace, file, (fraction) => change(key, { fraction }));
        if (result.duplicate) change(key, { fraction: 1, note: "Already in this workspace." });
        else setUploads((all) => all.filter((item) => item.key !== key));
      } catch (error) {
        change(key, { error: (error as Error).message });
      }
      await refresh();
    }
  }

  async function remove(file: StoredFile) {
    if (!window.confirm(`Delete ${file.file_name}? This can't be undone.`)) return;
    try {
      await deleteFile(workspace, file.id);
      await refresh();
    } catch (error) {
      setProblem((error as Error).message);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 pb-4">
      <button
        type="button"
        className={`rounded-lg border border-dashed px-3 py-5 text-sm ${dragging ? "border-accent bg-accent-soft" : "border-line"}`}
        onClick={() => picker.current?.click()}
        onDragOver={(event) => {
          event.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          void add(event.dataTransfer.files);
        }}
      >
        <span className="font-medium text-accent">Choose files</span> or drop them here
      </button>
      <input
        ref={picker}
        type="file"
        multiple
        hidden
        accept={ACCEPT}
        onChange={(event) => {
          void add(event.target.files);
          event.target.value = "";
        }}
      />
      {problem && (
        <p role="alert" className="text-sm text-danger">
          {problem}
        </p>
      )}
      <ul className="flex flex-col divide-y divide-line">
        {uploads.map((item) => (
          <li key={item.key} className="py-2 text-sm">
            <p className="truncate">{item.name}</p>
            {item.error ? (
              <p className="text-danger">{item.error}</p>
            ) : (
              <p className="text-muted">
                {item.note ?? `Uploading ${Math.round(item.fraction * 100)}%`}
              </p>
            )}
          </li>
        ))}
        {files?.map((file) => (
          <FileRow key={file.id} workspace={workspace} file={file} onDelete={() => remove(file)} />
        ))}
      </ul>
      {files?.length === 0 && uploads.length === 0 && (
        <p className="text-sm text-muted">
          No files yet. Add documents, spreadsheets, images or recordings to ask about them.
        </p>
      )}
    </div>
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
    <li className="py-2 text-sm">
      <div className="flex items-start justify-between gap-2">
        <a
          href={contentUrl(workspace, file.id)}
          target="_blank"
          rel="noreferrer"
          title={file.file_name}
          className="min-w-0 truncate hover:underline"
        >
          {file.file_name}
        </a>
        <button
          type="button"
          aria-label={`Delete ${file.file_name}`}
          className="shrink-0 text-muted hover:text-danger"
          onClick={onDelete}
        >
          Delete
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
    </li>
  );
}
