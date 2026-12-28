import type { StoredFile } from "@/lib/api";
import { DEMO, DEMO_QUESTIONS, REPOSITORY } from "@/lib/demo";
import { KINDS, kindOf, type Kind } from "@/lib/kinds";
import { KindIcon } from "./icons";

/** The first screen: everything that can be added, and what to ask about it. */
export function Welcome({ onPick }: { onPick: (kinds: Kind[]) => void }) {
  return (
    <div className="@container my-auto">
      <h1 className="text-4xl leading-[1.05] font-semibold tracking-tight text-balance @2xl:text-5xl">
        Add anything. Ask about all of it.
      </h1>
      <p className="mt-4 max-w-prose text-[17px] text-pretty text-muted">
        Photos, videos, recordings, PDFs, spreadsheets: put them together and ask in your own
        words. Every answer links to the page, picture or moment it came from.
      </p>
      <ul className="mt-8 grid gap-3 @2xl:grid-cols-6">
        {KINDS.map((kind, index) => (
          <li key={kind.id} className={index < 3 ? "@2xl:col-span-2" : "@2xl:col-span-3"}>
            <button
              type="button"
              className="glass glass-button flex h-full w-full flex-col gap-3 rounded-[28px] p-4 text-left"
              onClick={() => onPick([kind])}
            >
              <span className="flex items-center gap-3">
                <KindIcon kind={kind.id} />
                <span className="min-w-0">
                  <span className="block text-[17px] leading-snug font-semibold">{kind.label}</span>
                  <span className="block text-sm text-muted">{kind.formats.join(", ")}</span>
                </span>
              </span>
              <span className="text-[15px]">“{kind.example}”</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The start of a chat when there are files already. */
export function Ready({
  files,
  onAsk,
}: {
  files: StoredFile[];
  onAsk: (question: string) => void;
}) {
  const waiting = files.filter((file) => ["queued", "processing"].includes(file.job.state)).length;
  const ready = files.filter((file) => file.job.state === "ready");
  const kinds = KINDS.filter((kind) => ready.some((file) => kindOf(file.file_name) === kind.id));
  const count = (number: number) => (number === 1 ? "1 file" : `${number} files`);
  return (
    <div className="my-auto flex flex-col items-center gap-4 text-center">
      {kinds.length > 0 && (
        <span className="flex gap-2">
          {kinds.map((kind) => (
            <KindIcon key={kind.id} kind={kind.id} />
          ))}
        </span>
      )}
      <h1 className="text-4xl leading-[1.05] font-semibold tracking-tight text-balance">
        {ready.length ? "What do you want to know?" : waiting ? "Reading your files" : "Add a file to start"}
      </h1>
      <p role="status" className="max-w-prose text-[17px] text-pretty text-muted">
        {ready.length > 0 && `${count(ready.length)} ready to ask about. `}
        {waiting > 0 && `${count(waiting)} still being read.`}
        {!ready.length && !waiting && "The files in this workspace could not be read."}
      </p>
      {DEMO && <DemoStart onAsk={onAsk} />}
    </div>
  );
}

function DemoStart({ onAsk }: { onAsk: (question: string) => void }) {
  return (
    <>
      <ul className="mt-2 grid w-full gap-3 text-left sm:grid-cols-2">
        {DEMO_QUESTIONS.map((question) => (
          <li key={question}>
            <button
              type="button"
              className="glass glass-button h-full w-full rounded-3xl px-5 py-4 text-left text-[15px] font-medium"
              onClick={() => onAsk(question)}
            >
              {question}
            </button>
          </li>
        ))}
      </ul>
      <p className="max-w-prose text-sm text-pretty text-muted">
        This is a demo that replays answers recorded from the real app.{" "}
        <a className="text-accent underline" href={REPOSITORY}>
          Get the app on GitHub
        </a>{" "}
        to ask about your own files.
      </p>
    </>
  );
}
