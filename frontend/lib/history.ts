export type Turn = { role: "user" | "assistant"; content: string };
export type Exchange = { question: string; text: string; status: string };

const MAX_EXCHANGES = 6;
const MAX_CHARS = 8000; // the API's limit for one turn

/** The earlier questions that were answered, so a follow-up question can be understood. */
export function toHistory(exchanges: Exchange[]): Turn[] {
  return exchanges
    .filter((item) => item.status === "answered" && item.text.trim())
    .slice(-MAX_EXCHANGES)
    .flatMap((item): Turn[] => [
      { role: "user", content: item.question },
      { role: "assistant", content: item.text.slice(0, MAX_CHARS) },
    ]);
}

/** Turn [1] into a link, which the answer view draws as a citation button. */
export function linkCitations(text: string): string {
  return text.replace(/\[(\d+)\](?!\()/g, "[$1](#cite-$1)");
}
