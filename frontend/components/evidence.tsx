"use client";

import { useEffect, useRef } from "react";
import {
  contentUrl,
  imageUrl,
  type Citation,
  type PassageCitation,
  type QueryCitation,
} from "@/lib/api";
import { clock } from "@/lib/clock";
import { SafeMarkdown } from "./answer";
import { Player } from "./player";

const HAS_TABLE = /^\|[-:| ]+\|$/m;

export function Evidence({
  workspace,
  citation,
  onClose,
}: {
  workspace: string;
  citation: Citation;
  onClose: () => void;
}) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    panel.current?.focus();
  }, [citation]);

  return (
    <section
      ref={panel}
      tabIndex={-1}
      aria-label={`Source ${citation.number}`}
      className="fixed inset-x-0 bottom-0 flex max-h-[75dvh] flex-col gap-4 overflow-y-auto border-t border-line bg-panel p-4 outline-none lg:static lg:max-h-none lg:w-sm lg:shrink-0 lg:border-t-0 lg:border-l xl:w-lg"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">Source {citation.number}</h2>
        <button type="button" className="text-sm text-muted hover:text-ink" onClick={onClose}>
          Close
        </button>
      </div>
      {citation.kind === "passage" ? (
        <Passage workspace={workspace} citation={citation} />
      ) : (
        <Query citation={citation} />
      )}
    </section>
  );
}

function Passage({ workspace, citation }: { workspace: string; citation: PassageCitation }) {
  const { page, page_end: last, start_ms: start, end_ms: end } = citation;
  const isRecording = citation.modality === "video" || citation.modality === "audio";
  const times = start !== null && end !== null && `${clock(start)} to ${clock(end)}`;
  const pages = page && (last && last !== page ? `Pages ${page} to ${last}` : `Page ${page}`);
  const isPdf = citation.file_name.toLowerCase().endsWith(".pdf");
  const url = contentUrl(workspace, citation.file_id);
  return (
    <>
      <div className="text-sm">
        <p className="font-medium break-words">{citation.file_name}</p>
        <p className="text-muted">
          {[times, pages, citation.heading_path.join(" › ")].filter(Boolean).join(" · ")}
        </p>
        <a
          href={isPdf && page ? `${url}#page=${page}` : url}
          target="_blank"
          rel="noreferrer"
          className="text-accent hover:underline"
        >
          {isPdf ? (page ? `Open at page ${page}` : "Open file") : isRecording ? "Open file" : "Download file"}
        </a>
      </div>
      {isRecording && (
        <Player
          key={`${citation.file_id}-${start}`}
          workspace={workspace}
          citation={citation}
        />
      )}
      {citation.images.map((name) => (
        // The API serves this from another address, so Next.js can't optimise it.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          key={name}
          src={imageUrl(workspace, citation.file_id, name)}
          alt={`Image from ${citation.file_name}`}
          className="w-full rounded border border-line bg-white"
        />
      ))}
      <blockquote className="border-l-2 border-accent pl-3 text-sm break-words">
        {HAS_TABLE.test(citation.quote) ? (
          <div className="answer">
            <SafeMarkdown>{citation.quote}</SafeMarkdown>
          </div>
        ) : (
          <p className="whitespace-pre-wrap">{citation.quote}</p>
        )}
      </blockquote>
      {citation.images.length > 0 && (
        <p className="text-sm text-muted">
          Descriptions of pictures are written by a model and can be wrong. Trust the picture.
        </p>
      )}
    </>
  );
}

function Query({ citation }: { citation: QueryCitation }) {
  return (
    <>
      <ul className="text-sm">
        {citation.tables.map((table) => (
          <li key={`${table.file_id}-${table.table}`} className="break-words">
            <span className="font-medium">{table.file_name}</span>
            <span className="text-muted">
              {table.sheet && ` · sheet ${table.sheet}`}
              {table.page && ` · page ${table.page}`}
            </span>
          </li>
        ))}
      </ul>
      <div className="max-h-96 shrink-0 overflow-auto rounded border border-line">
        <table className="w-full text-left text-sm">
          <thead className="sticky top-0 bg-page">
            <tr>
              {citation.columns.map((column, index) => (
                <th key={index} scope="col" className="px-2 py-1 font-medium">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {citation.rows.map((row, index) => (
              <tr key={index} className="border-t border-line">
                {row.map((value, cell) => (
                  <td key={cell} className={`px-2 py-1 whitespace-nowrap ${typeof value === "number" ? "text-right tabular-nums" : ""}`}>
                    {value === null ? <span className="text-muted">empty</span> : String(value)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {citation.rows.length === 0 && (
        <p className="text-sm text-muted">The query found no rows.</p>
      )}
      {citation.truncated && (
        <p className="text-sm text-warn">
          Only the first {citation.rows.length} rows are shown, and the answer used only these.
        </p>
      )}
      <div>
        <h3 className="text-sm font-medium">Query</h3>
        <pre className="mt-1 rounded border border-line bg-page p-3 text-xs whitespace-pre-wrap">
          {citation.sql}
        </pre>
      </div>
    </>
  );
}
