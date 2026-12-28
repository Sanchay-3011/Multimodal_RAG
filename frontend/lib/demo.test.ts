import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { DEMO_QUESTIONS, respond } from "./demo.ts";

const folder = new URL("../demo/", import.meta.url);
const recording = readFileSync(new URL("data.json", folder), "utf8");
globalThis.fetch = async () => new Response(recording);

const ask = (question: string, file_ids: string[] | null = null) =>
  respond("/workspaces/default/chat", {
    method: "POST",
    body: JSON.stringify({ question, chat_id: "c1", file_ids }),
  }).then((response) => response.text());

test("the demo answers every question it suggests", async () => {
  const replies = await Promise.all(DEMO_QUESTIONS.map((question) => ask(question)));
  for (const reply of replies) {
    assert.match(reply, /event: citation/);
    assert.match(reply, /event: done/);
  }
  assert.match(await ask("Who are you?"), /event: error/);
  assert.match(await ask(DEMO_QUESTIONS[0], ["a.pdf"]), /All files/);
  const saved = await (await respond("/workspaces/default/chats/c1")).json();
  assert.equal(saved.turns.length, DEMO_QUESTIONS.length + 2);
});

test("every file and picture of the demo exists", () => {
  const names = new Set<string>(recording.match(/[\w-]+\.(?:jpg|png|csv|pdf|mp4|txt)/g));
  assert.ok(names.size > 5);
  for (const name of names) assert.ok(existsSync(new URL(name, folder)), name);
});
