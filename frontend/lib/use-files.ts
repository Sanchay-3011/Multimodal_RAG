"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteFile, listFiles, uploadFile, type StoredFile } from "./api";

const POLL_MS = 2000;

export type Upload = { key: string; name: string; fraction: number; error?: string; note?: string };

/** The files of a workspace, kept up to date while the worker reads them. */
export function useFiles(workspace: string) {
  const [files, setFiles] = useState<StoredFile[] | null>(null);
  const [problem, setProblem] = useState("");
  const [uploads, setUploads] = useState<Upload[]>([]);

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
    if (!window.confirm(`Delete ${file.file_name}? This can't be undone. Saved chats keep the passages they quoted from it.`)) return;
    try {
      await deleteFile(workspace, file.id);
      await refresh();
    } catch (error) {
      setProblem((error as Error).message);
    }
  }

  return { files, problem, uploads, add, remove };
}
