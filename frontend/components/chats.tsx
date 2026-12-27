import type { ChatSummary } from "@/lib/api";
import { TrashIcon } from "./icons";

export function Chats({
  chats,
  problem,
  current,
  onOpen,
  onDelete,
}: {
  chats: ChatSummary[] | null;
  problem: string;
  current: string;
  onOpen: (id: string) => void;
  onDelete: (chat: ChatSummary) => void;
}) {
  return (
    <nav aria-label="Chats" className="flex flex-col gap-1">
      <h2 className="px-1 text-sm font-semibold text-muted">Chats</h2>
      {problem && (
        <p role="alert" className="px-1 text-sm text-danger">
          {problem}
        </p>
      )}
      {chats?.length === 0 && (
        <p className="px-1 text-sm text-muted">Your earlier chats will be listed here.</p>
      )}
      <ul className="flex max-h-[30dvh] flex-col gap-1 overflow-y-auto">
        {chats?.map((chat) => (
          <li
            key={chat.id}
            className={`flex items-center rounded-2xl text-sm ${chat.id === current ? "well" : ""}`}
          >
            <button
              type="button"
              title={chat.title}
              aria-current={chat.id === current ? "page" : undefined}
              className={`min-w-0 flex-1 truncate rounded-2xl px-3 py-2.5 text-left hover:text-accent ${chat.id === current ? "font-semibold" : ""}`}
              onClick={() => onOpen(chat.id)}
            >
              {chat.title}
            </button>
            <button
              type="button"
              aria-label={`Delete chat ${chat.title}`}
              className="mr-1 shrink-0 rounded-full p-2 text-muted hover:text-danger"
              onClick={() => onDelete(chat)}
            >
              <TrashIcon />
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}
