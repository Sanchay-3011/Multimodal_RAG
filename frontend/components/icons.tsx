import type { ReactNode } from "react";
import type { KindId } from "@/lib/kinds";

const GLYPHS: Record<KindId, ReactNode> = {
  document: (
    <>
      <path d="M7 3.5h6.5L18 8v11a1.5 1.5 0 0 1-1.5 1.5h-9.5A1.5 1.5 0 0 1 5.5 19V5A1.5 1.5 0 0 1 7 3.5Z" />
      <path d="M13.2 3.8V8.3H17.7M8.8 12.5h6M8.8 16h4" />
    </>
  ),
  photo: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="3" />
      <circle cx="8.7" cy="9.5" r="1.6" />
      <path d="m4 17 4.8-4.3 3.2 2.8 3.7-4 4.6 4.6" />
    </>
  ),
  video: (
    <>
      <rect x="3" y="6" width="12.5" height="12" rx="3" />
      <path d="m15.5 10.8 5.5-3v8.4l-5.5-3" />
    </>
  ),
  audio: <path d="M4 10v4M8 7v10M12 4v16M16 8v8M20 10.5v3" />,
  table: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="3" />
      <path d="M3.5 9.5h17M3.5 14.5h17M10 9.5v10" />
    </>
  ),
};

function Glyph({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      aria-hidden="true"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
    >
      {children}
    </svg>
  );
}

/** A coloured tile, so that each kind of file is recognisable everywhere. */
export function KindIcon({ kind, small = false }: { kind: KindId; small?: boolean }) {
  return (
    <span data-kind={kind} className={`kind-icon ${small ? "size-8 rounded-[10px]" : "size-12 rounded-2xl"}`}>
      <Glyph className={small ? "size-[18px]" : "size-7"}>{GLYPHS[kind]}</Glyph>
    </span>
  );
}

export const PlusIcon = () => (
  <Glyph className="size-5">
    <path d="M12 5v14M5 12h14" />
  </Glyph>
);

export const SendIcon = () => (
  <Glyph className="size-5">
    <path d="M12 19V5M6 11l6-6 6 6" />
  </Glyph>
);

export const StopIcon = () => (
  <Glyph className="size-5">
    <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
  </Glyph>
);

export const CloseIcon = () => (
  <Glyph className="size-4">
    <path d="m6 6 12 12M18 6 6 18" />
  </Glyph>
);

export const TrashIcon = () => (
  <Glyph className="size-4">
    <path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l.8 12.5h9.4L17.5 7M10.3 11v5M13.7 11v5" />
  </Glyph>
);

export const ChevronIcon = () => (
  <Glyph className="size-4 shrink-0">
    <path d="m7 14.5 5-5 5 5" />
  </Glyph>
);

export const NewChatIcon = () => (
  <Glyph className="size-5">
    <path d="M12.5 5H7a2.5 2.5 0 0 0-2.5 2.5V17A2.5 2.5 0 0 0 7 19.5h9.5A2.5 2.5 0 0 0 19 17v-5.5" />
    <path d="M10 14.2l.5-2.700 7.300-7.300 2.2 2.2-7.300 7.300-2.700.5Z" />
  </Glyph>
);
