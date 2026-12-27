import { readFileSync } from "node:fs";
import { accept, kindOf, KINDS } from "./kinds.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { clock } from "./clock.ts";
import { linkCitations, toHistory } from "./history.ts";
import { decode, readEvents } from "./sse.ts";

async function collect(chunks: string[]) {
  async function* source() {
    yield* chunks;
  }
  return Array.fromAsync(readEvents(source()));
}

test("events are read whole, however they are cut", async () => {
  const text = 'event: text\ndata: {"text":"a\\n\\nb"}\n\nevent: done\ndata: {}\n\n';
  const wanted = [
    { event: "text", data: '{"text":"a\\n\\nb"}' },
    { event: "done", data: "{}" },
  ];
  assert.deepEqual(await collect([text]), wanted);
  assert.deepEqual(await collect([...text]), wanted);
  assert.deepEqual(await collect([text.slice(0, -1)]), wanted.slice(0, 1));
});

test("a character cut between two packets survives", async () => {
  const bytes = new TextEncoder().encode("Zürich 東京");
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of bytes) controller.enqueue(new Uint8Array([byte]));
      controller.close();
    },
  });
  assert.equal((await Array.fromAsync(decode(body))).join(""), "Zürich 東京");
});

test("history holds only recent questions that were answered", () => {
  const items = Array.from({ length: 9 }, (_, n) => ({
    question: `q${n}`,
    text: n === 8 ? "x".repeat(9000) : `a${n}`,
    status: n === 7 ? "no_evidence" : "answered",
  }));
  const history = toHistory(items);
  assert.equal(history.length, 12);
  assert.deepEqual(history[0], { role: "user", content: "q2" });
  assert.equal(history.at(-1)?.content.length, 8000);
});

test("citations become links, and other brackets stay", () => {
  assert.equal(linkCitations("Yes [1][12]. See [a] x[2](u)"), "Yes [1](#cite-1)[12](#cite-12). See [a] x[2](u)");
});

test("times are written like in the answers", () => {
  assert.deepEqual([0, 65_999, 3_725_000].map(clock), ["0:00", "1:05", "1:02:05"]);
});

test("the page offers exactly the file types that the API accepts", () => {
  const source = readFileSync("../backend/app/ingestion/detect.py", "utf8");
  const list = source.slice(source.indexOf("ACCEPTED_TYPES")).split("\n}")[0];
  const accepted = [...list.matchAll(/^ {4}"(\w+)":/gm)].map((match) => `.${match[1]}`);
  assert.deepEqual(accept(KINDS).split(",").sort(), accepted.sort());
  assert.deepEqual(["Q3.XLSX", "a.b.mov"].map(kindOf), ["table", "video"]);
});
