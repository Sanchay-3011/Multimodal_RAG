/** The kinds of files people can add. The extensions must match the API's list. */

export type KindId = "document" | "table" | "photo" | "video" | "audio";

export type Kind = {
  id: KindId;
  label: string;
  formats: string[];
  extensions: string[];
  example: string;
};

export const KINDS: Kind[] = [
  {
    id: "document",
    label: "Documents",
    formats: ["PDF", "Word", "PowerPoint", "HTML", "Markdown", "Text"],
    extensions: ["pdf", "docx", "pptx", "html", "htm", "md", "txt"],
    example: "What does the contract say about late delivery?",
  },
  {
    id: "photo",
    label: "Photos and images",
    formats: ["JPG", "PNG", "WebP", "GIF"],
    extensions: ["png", "jpg", "jpeg", "webp", "gif"],
    example: "Which bar in this chart is the highest?",
  },
  {
    id: "video",
    label: "Videos",
    formats: ["MP4", "MOV", "MKV", "WebM"],
    extensions: ["mp4", "mov", "mkv", "webm"],
    example: "When do they show the emergency number?",
  },
  {
    id: "audio",
    label: "Audio",
    formats: ["MP3", "WAV", "M4A", "FLAC", "OGG"],
    extensions: ["mp3", "wav", "m4a", "flac", "ogg"],
    example: "What did we decide in this meeting?",
  },
  {
    id: "table",
    label: "Spreadsheets and data",
    formats: ["Excel", "CSV", "JSON", "Parquet"],
    extensions: ["xlsx", "csv", "json", "parquet"],
    example: "What were total sales in March?",
  },
];

export function accept(kinds: Kind[]): string {
  return kinds.flatMap((kind) => kind.extensions.map((extension) => `.${extension}`)).join(",");
}

export function kindOf(fileName: string): KindId {
  const extension = fileName.slice(fileName.lastIndexOf(".") + 1).toLowerCase();
  return KINDS.find((kind) => kind.extensions.includes(extension))?.id ?? "document";
}
