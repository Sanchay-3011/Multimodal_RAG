import { DEMO, demoUrl, NO_UPLOADS, respond } from "./demo";
import { decode, readEvents } from "./sse";
import type { Turn } from "./history";

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

export type ApiProblem = { code: string; message: string };

export type Column = { name: string; original: string; type: string; note: string | null };

export type Table = {
  name: string;
  sheet: string | null;
  page: number | null;
  row_count: number;
  columns: Column[];
  skipped_rows: string[];
};

export type StoredFile = {
  id: string;
  file_name: string;
  size_bytes: number;
  detected_type: string | null;
  page_count: number | null;
  tables: Table[] | null;
  notes: string[];
  job: { state: "queued" | "processing" | "ready" | "failed"; stage: string | null; error: ApiProblem | null };
};

export type PassageCitation = {
  kind: "passage";
  number: number;
  file_id: string;
  file_name: string;
  page: number | null;
  page_end: number | null;
  heading_path: string[];
  quote: string;
  modality: "text" | "image" | "video" | "audio";
  images: string[];
  start_ms: number | null;
  end_ms: number | null;
};

export type QueryCitation = {
  kind: "query";
  number: number;
  tables: {
    file_id: string;
    file_name: string;
    sheet: string | null;
    page: number | null;
    table: string;
  }[];
  sql: string;
  columns: string[];
  rows: (string | number | boolean | null)[][];
  truncated: boolean;
};

export type Citation = PassageCitation | QueryCitation;
export type AnswerStatus = "answered" | "no_evidence" | "unsupported";
export type TurnStatus = AnswerStatus | "working" | "failed" | "stopped";

export type ChatSummary = { id: string; title: string; updated_at: number };

export type SavedTurn = {
  id: string;
  question: string;
  status: TurnStatus;
  text: string;
  error: string | null;
  citations: Citation[];
  file_ids: string[] | null;
};

export type ChatEvent =
  | { event: "text"; data: { text: string } }
  | { event: "citation"; data: Citation }
  | { event: "done"; data: { status: AnswerStatus; route: string } }
  | { event: "error"; data: ApiProblem & { retry_after: number | null } };

const UNREACHABLE = "The server can't be reached. Is the API running?";

const chatsUrl = (workspace: string) => `${API_URL}/workspaces/${workspace}/chats`;
const filesUrl = (workspace: string) => `${API_URL}/workspaces/${workspace}/files`;

export const contentUrl = (workspace: string, fileId: string) =>
  DEMO ? demoUrl(fileId) : `${filesUrl(workspace)}/${fileId}/content`;

export const imageUrl = (workspace: string, fileId: string, name: string) =>
  DEMO ? demoUrl(name) : `${filesUrl(workspace)}/${fileId}/images/${name}`;

function messageFrom(body: string): string {
  try {
    const parsed = JSON.parse(body) as { error?: ApiProblem };
    return parsed.error?.message ?? "Something went wrong on the server.";
  } catch {
    return "Something went wrong on the server.";
  }
}

async function request(url: string, init?: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await (DEMO ? respond(url, init) : fetch(url, init));
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new Error(UNREACHABLE);
  }
  if (!response.ok) {
    const problem = new Error(messageFrom(await response.text()));
    throw Object.assign(problem, { status: response.status });
  }
  return response;
}

export async function listFiles(workspace: string): Promise<StoredFile[]> {
  const response = await request(filesUrl(workspace), { cache: "no-store" });
  return ((await response.json()) as { files: StoredFile[] }).files;
}

export async function deleteFile(workspace: string, fileId: string): Promise<void> {
  await request(`${filesUrl(workspace)}/${fileId}`, { method: "DELETE" });
}

export async function listChats(workspace: string): Promise<ChatSummary[]> {
  const response = await request(chatsUrl(workspace), { cache: "no-store" });
  return ((await response.json()) as { chats: ChatSummary[] }).chats;
}

export async function getTurns(workspace: string, chatId: string): Promise<SavedTurn[]> {
  const response = await request(`${chatsUrl(workspace)}/${chatId}`, { cache: "no-store" });
  return ((await response.json()) as { turns: SavedTurn[] }).turns;
}

export async function deleteChat(workspace: string, chatId: string): Promise<void> {
  await request(`${chatsUrl(workspace)}/${chatId}`, { method: "DELETE" });
}

/** Upload one file. fetch() can't report upload progress, so this uses XMLHttpRequest. */
export function uploadFile(
  workspace: string,
  file: File,
  onProgress: (fraction: number) => void,
): Promise<{ duplicate: boolean }> {
  if (DEMO) return Promise.reject(new Error(NO_UPLOADS));
  return new Promise((resolve, reject) => {
    const body = new FormData();
    body.append("file", file);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", filesUrl(workspace));
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    xhr.onerror = () => reject(new Error(UNREACHABLE));
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(JSON.parse(xhr.responseText));
      else reject(new Error(messageFrom(xhr.responseText)));
    };
    xhr.send(body);
  });
}

export async function* ask(
  workspace: string,
  question: string,
  chatId: string,
  fileIds: string[],
  history: Turn[],
  signal: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const response = await request(`${API_URL}/workspaces/${workspace}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      question,
      history,
      chat_id: chatId,
      file_ids: fileIds.length ? fileIds : null,
    }),
    signal,
  });
  if (!response.body) throw new Error("The server sent an empty answer.");
  for await (const { event, data } of readEvents(decode(response.body))) {
    yield { event, data: JSON.parse(data) } as ChatEvent;
  }
}
