import { KINDS, type Kind } from "@/lib/kinds";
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
