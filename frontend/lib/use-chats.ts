"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteChat, listChats, type ChatSummary } from "./api";

/** The saved chats of a workspace, newest first. */
export function useChats(workspace: string) {
  const [chats, setChats] = useState<ChatSummary[] | null>(null);
  const [problem, setProblem] = useState("");

  const refresh = useCallback(
    () =>
      listChats(workspace).then(
        (list) => {
          setChats(list);
          setProblem("");
        },
        (error: Error) => setProblem(error.message),
      ),
    [workspace],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  /** Returns whether the chat is gone. */
  async function remove(chat: ChatSummary): Promise<boolean> {
    if (!window.confirm(`Delete the chat "${chat.title}"? This can't be undone.`)) return false;
    try {
      await deleteChat(workspace, chat.id);
      await refresh();
      return true;
    } catch (error) {
      setProblem((error as Error).message);
      return false;
    }
  }

  return { chats, problem, refresh, remove };
}
