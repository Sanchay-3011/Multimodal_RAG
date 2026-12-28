/** A stand-in for the API that replays recorded answers, for the demo page. It has no server. */

import type { ChatSummary, Citation, SavedTurn, StoredFile } from "./api";

export const DEMO = process.env.NEXT_PUBLIC_DEMO === "1";
export const REPOSITORY = "https://github.com/Sanchay-3011/Multimodal_RAG";

/** Questions with a recorded answer that make sense on their own. */
export const DEMO_QUESTIONS = [
  "Which site had the most unplanned downtime in 2025?",
  "How many units of each product were ordered in 2025?",
  "What colour is the emergency stop lever in the video?",
  "What happened with pump 7?",
];

export const NO_UPLOADS =
  "This demo can't read new files, because it has no server. Run the app on your computer to add your own.";
const NOT_RECORDED = "This demo only replays recorded answers. Start a new chat and pick a question there.";
const ALL_FILES = "These answers were recorded with all files. Choose All files to replay them.";
const WORD_MS = 35;
const SEARCH_MS = 700;

const folder = `${process.env.NEXT_PUBLIC_BASE_PATH ?? ""}/demo`;
export const demoUrl = (name: string) => `${folder}/${name}`;

type Recorded = {
  files: StoredFile[];
  chats: ChatSummary[];
  turns: Record<string, SavedTurn[]>;
};

let loading: Promise<Recorded> | undefined;
const recorded = (): Promise<Recorded> =>
  (loading ??= fetch(demoUrl("data.json")).then((response) => response.json()));

const problem = (status: number, message: string) =>
  Response.json({ error: { code: "demo", message } }, { status });

const plain = (question: string) => question.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Answer a request to the API. Changes last until the page is reloaded. */
export async function respond(url: string, init?: RequestInit): Promise<Response> {
  const data = await recorded();
  const [, kind, id] = /\/workspaces\/[^/]+\/(files|chats|chat)(?:\/([^/]+))?$/.exec(url) ?? [];
  if (kind === "chat") return replay(data, JSON.parse(String(init?.body)), init?.signal);
  if (kind === "files" && !id) return Response.json({ files: data.files });
  if (kind === "files") return problem(403, "The files of this demo can't be deleted.");
  if (!id) return Response.json({ chats: data.chats });
  if (!data.turns[id]) return problem(404, "Chat not found.");
  if (init?.method !== "DELETE") return Response.json({ id, turns: data.turns[id] });
  data.chats = data.chats.filter((chat) => chat.id !== id);
  delete data.turns[id];
  return new Response(null, { status: 204 });
}

type Question = { question: string; chat_id: string; file_ids: string[] | null };

function replay(data: Recorded, asked: Question, signal?: AbortSignal | null): Response {
  const known = Object.values(data.turns)
    .flat()
    .find((turn) => turn.status === "answered" && plain(turn.question) === plain(asked.question));
  const error = asked.file_ids ? ALL_FILES : known ? null : NOT_RECORDED;
  const turn: SavedTurn = {
    id: crypto.randomUUID(),
    question: asked.question,
    status: "stopped",
    text: "",
    error: null,
    citations: [],
    file_ids: asked.file_ids,
  };
  const others = data.chats.filter((chat) => chat.id !== asked.chat_id);
  const title = data.chats.find((chat) => chat.id === asked.chat_id)?.title ?? asked.question;
  data.chats = [{ id: asked.chat_id, title, updated_at: Date.now() }, ...others];
  data.turns[asked.chat_id] = [...(data.turns[asked.chat_id] ?? []), turn];

  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    async start(stream) {
      const send = (event: string, value: object) =>
        stream.enqueue(encoder.encode(`event: ${event}\ndata: ${JSON.stringify(value)}\n\n`));
      const stop = () => stream.error(new DOMException("Stopped", "AbortError"));
      await wait(SEARCH_MS);
      if (signal?.aborted) return stop();
      if (error || !known) {
        Object.assign(turn, { status: "failed", error });
        send("error", { code: "demo", message: error, retry_after: null });
        return stream.close();
      }
      const waiting: Citation[] = [...known.citations];
      for (const word of known.text.match(/\s*\S+/g) ?? []) {
        if (signal?.aborted) return stop();
        turn.text += word;
        send("text", { text: word });
        while (waiting.length && turn.text.includes(`[${waiting[0].number}]`)) {
          const citation = waiting.shift()!;
          turn.citations.push(citation);
          send("citation", citation);
        }
        await wait(WORD_MS);
      }
      turn.status = "answered";
      send("done", { status: "answered", route: "vector" });
      stream.close();
    },
  });
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}
