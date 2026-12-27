"use client";

import { useState, type SyntheticEvent } from "react";
import { contentUrl, type PassageCitation } from "@/lib/api";
import { clock } from "@/lib/clock";

/** Play the recording from the cited moment. */
export function Player({ workspace, citation }: { workspace: string; citation: PassageCitation }) {
  const [failed, setFailed] = useState(false);
  const start = citation.start_ms ?? 0;
  const props = {
    src: contentUrl(workspace, citation.file_id),
    controls: true,
    preload: "metadata",
    className: "w-full shrink-0 rounded-2xl",
    "aria-label": `${citation.file_name}, from ${clock(start)}`,
    onLoadedMetadata: (event: SyntheticEvent<HTMLMediaElement>) => {
      event.currentTarget.currentTime = start / 1000;
    },
    onError: () => setFailed(true),
  };
  if (failed)
    return (
      <p className="text-sm text-warn">
        This browser can&apos;t play the file. Open it in another player and go to {clock(start)}.
      </p>
    );
  return citation.modality === "video" ? <video {...props} /> : <audio {...props} />;
}
