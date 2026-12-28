# Multimodal RAG

Users upload any mix of structured data (CSV, XLSX, JSON, Parquet) and unstructured data (PDF, DOCX, PPTX, HTML, MD, TXT, images, video, audio), then ask questions in chat. The system picks the right retrieval path, or combines several, and answers with citations.

## Core design rule

Structured and unstructured data take different paths. Don't merge them.

- **Structured → SQL.** Load tables into DuckDB and answer with generated SQL. Never chunk and embed rows: vector search can't count, sum, filter or join. Embed only a **table card** (name, columns, types, sample values) so the right table can be found. Cards go to Groq, so list all values only for columns whose values repeat.
- **Unstructured → hybrid retrieval.** Dense + BM25 search, fused with RRF, then reranked. BM25 is Qdrant's own text index, with word rarity counted per workspace, not sparse vectors.
- **Images → caption for search, pixels for answers.** Embed a VLM-written caption plus OCR text, but pass the original image to the LLM when answering.
- **Video → timestamped segments.** Turn each video into segments holding transcript + keyframe captions, and index those like text. Never embed or send a whole video. Audio files use the same path without keyframes.

## Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic v2, `uv` |
| Parsing | Docling (layout, tables), RapidOCR on ONNX Runtime for scans (its PyTorch model file fails PyTorch's safe loading) |
| Video and audio | ffmpeg, PySceneDetect (keyframes), faster-whisper (transcripts) |
| Vector store | Qdrant (dense vectors + a BM25 text index in one collection) |
| LLM | Groq API (`groq` SDK): Qwen 3.8 27B writes SQL and answers (a Groq preview model, so it can be withdrawn at short notice), GPT-OSS 20B rewrites questions and routes |
| Embeddings, reranker | Local with sentence-transformers and PyTorch: Qwen3-Embedding-0.6B, bge-reranker-v2-m3 |
| Structured store | DuckDB, one file per uploaded dataset. `python-calamine` reads Excel, `sqlglot` checks generated SQL |
| Metadata and jobs | SQLite (WAL mode) |
| Frontend | Next.js, TypeScript, Tailwind, react-markdown |
| Tests | pytest, ruff, mypy |

- LLM, VLM, embedding and reranker model names come from `.env`. Never hardcode them.
- All model calls go through `app/llm/`. No provider SDK imports anywhere else.
- No LangChain or LlamaIndex. Keep the pipeline in plain Python so it stays debuggable.
- Ask before adding a major dependency or swapping anything in this table.
- Check current library docs before using an API you aren't sure about.

## Structure

```
backend/
  app/
    api/          # routes only, no business logic
    ingestion/    # detect, parse, chunk, caption, load tables, video
    retrieval/    # router, vector search, sql, fusion, rerank
    generation/   # prompt building, answering, citations
    llm/          # provider wrappers
    storage/      # qdrant, duckdb, sqlite, file store
    prompts/      # prompt templates as files, not inline strings
    config.py
    worker.py     # ingestion worker, separate process from the API
  tests/
  evals/          # golden dataset and eval runner
frontend/
docker-compose.yml  # qdrant
```

## Ingestion

`upload → check name and size, hash, store (API) → detect type → parse → index → ready (worker)`

1. Detect type from file content, not just the extension. CSV, MD and TXT can't be told apart by content, so once the content is confirmed to be text, the extension decides.
2. SHA-256 each file while the upload streams to disk. The same file in the same workspace must not be indexed twice: a duplicate returns the existing job, unless that job failed, in which case it is retried under the new name.
3. Upload returns a `job_id` as soon as the file is stored. The API rejects unsupported extensions, empty files and oversized files. The worker checks the content, so a fake extension is accepted and then fails its job with a reason.
4. Job states: `queued`, `processing`, `ready`, `failed`. A failure stores a readable reason and is shown in the UI. Never fail silently.
5. Re-running a job must be idempotent: clear that file's old index entries first.
6. The worker claims a job with a lease and renews it with a heartbeat. If the worker dies, the job is claimed again when the lease expires, up to 3 attempts. Every worker write must match its claim token.
7. Deleting a file removes its raw file, vectors, DuckDB file and metadata. Saved chats keep the passages they quoted from it, and the UI says so before deleting.

**Unstructured**
- Chunk along document structure (headings, sections), up to 512 tokens. No overlap: Docling's chunker has no option for it. Add it only if evals show answers lost at chunk boundaries.
- Parse in a child process with a page limit and a timeout, so a file that crashes or hangs the parser fails one job, not the worker.
- Prepend the document title and heading path to the chunk text before embedding. Docling puts all PDF headings on one level unless `heading_hierarchy_options` is on. Without it, chunks lose which product or part they belong to, and answers mix them up.
- Never split a table across chunks without repeating its header row.
- Tables inside documents: index as Markdown. If a table is clean and has 10+ rows, also load it into DuckDB, if every column has a heading.
- Extract embedded figures and send them through the image path, linked to their page. Skip small ones (logos, icons) and repeats, up to `MAX_FIGURES` per document. If captioning fails, the document is still indexed and a note on the file says what is missing.

**Images**
- Store each image as an upright RGB JPEG of at most 1,536 pixels a side, on white if it was transparent. Read its text with RapidOCR in the parser's child process.
- Captions are saved in SQLite by image hash and model, so a retry doesn't pay for them again. An uploaded image without a caption fails its job.
- Groq allows 3 images per request and counts each as 2,048 tokens. Send at most `ANSWER_IMAGES`, and if the request is still too large, answer from the captions.

**Structured**
- Normalize column names to snake_case and keep a map to the originals.
- Each Excel sheet is its own table. Detect the real header row; don't assume it is row 1.
- Infer types carefully. Keep IDs, phone numbers and codes with leading zeros as text. Dates that could be day first or month first stay text, with a note on the card.
- Leave out title rows above the header, and total rows and notes at the end, or sums count twice. List what was left out in `skipped_rows`.
- DuckDB reads only UTF-8, so decode CSVs first. It also accepts a JSON list cut off after a comma, so check the end of the file.
- Load tables in the parser's child process, like documents.
- Flatten nested JSON into tables where it is regular. Otherwise treat it as text.

**Video and audio**
- Probe with `ffprobe` first. Handle files with no audio track, and use an embedded subtitle track instead of transcribing when there is one.
- Transcribe with timestamps. Keep the original language; don't translate silently.
- Take one keyframe per detected scene, plus one every 30s in long static scenes. Look for scenes in a small copy (360p, 5 frames a second), by brightness only, or slide changes are missed.
- Compare keyframes by the share of a 64×36 grid that changed. Usual perceptual hashes see all white slides as the same picture. Frames that look alike share one caption, but every segment keeps its picture. `MAX_KEYFRAMES` caps the captions per video.
- Use word timestamps. Whisper's line times stretch over the silence that VAD removed. Drop lines that are too fast to have been said (`is_invented`).
- Send keyframes through the image path (caption + OCR), so slides and on-screen text are searchable.
- Build segments of about 30-60s, cut at sentence and scene boundaries. Each holds its transcript, keyframe captions and OCR text.
- Report progress per stage (`transcribing`, `extracting frames`, `captioning`, `indexing`) and save each stage's output in `DATA_DIR/work/<file_id>`, so a retry resumes instead of starting over.

Every chunk carries: `workspace_id, file_id, file_name, modality, page, heading_path, chunk_index`, plus `image_path` for images and `start_ms, end_ms, keyframe_paths` for video and audio.

## Query flow

`question → rewrite using chat history → route → retrieve → fuse/rerank → answer with citations`

- The router returns validated structured output: `sql`, `vector`, or `both`, plus the relevant tables. If unsure, use `both`.
- The router model is asked only when the workspace has both tables and documents that match. If it fails, use `both`.
- For `both`, the router also returns an order: `parallel`, `tables_first` (search the documents for what the query returned, as in "what does the contract say about our top customer?") or `documents_first` (show the passages to the SQL model). It splits the question into a part for each side.
- Vector path: top 30 from hybrid search, rerank to the top 6.
- Video hits: pass the segment transcript plus at most 3 keyframes to the LLM, and include the neighbouring segments when the answer may cross a boundary.
- SQL path: table cards (top 4) → generate SQL → validate → execute → on error, feed the error back and retry, max 2 times. Then the model writes the answer from the result rows.
- `file_ids` limits a question to some files, for documents and tables alike. Leave it out for all files. The filter comes on top of `workspace_id`, never instead of it.
- The client can skip the router with `source`: `documents` or `tables`. The default is `auto`. The web interface doesn't offer it; evals use it.
- The LLM never does arithmetic over raw rows. Numbers come from SQL.
- If the evidence doesn't support an answer, say so. Don't fall back to the model's own knowledge. The model replies `NO_ANSWER`, which becomes status `no_evidence`. An answer without a valid citation gets status `unsupported`.
- Search ignores chunks of files that aren't `ready` in SQLite.
- Citations: file + page for PDF and PPTX, file + heading for other documents (they have no fixed pages), file + table + the SQL and its result rows for structured data, thumbnail for images, file + timestamp for video and audio. Passages are numbered and the model cites `[n]`; code removes any number that wasn't supplied. That proves a passage was retrieved, not that it supports the claim, so evals must check support.
- Stream answers over SSE: `text`, `citation`, then `done` or `error`. The client sends the chat history with each question.
- With a `chat_id`, the API saves the question and the answer in SQLite (`storage/chats.py`), also when the answer fails or is stopped halfway. Files belong to the workspace, so all its chats share them.

## Security (non-negotiable)

- Generated SQL is untrusted. Parse it with `sqlglot` and allow only a single `SELECT` (CTEs are fine) that reads the tables on offer. Refuse table functions, system views and any function not known to be safe: `query('...')` runs SQL hidden in a string, and `duckdb_databases()` shows file paths. Run the SQL written back from the checked tree, never the original text.
- Attach DuckDB files as `READ_ONLY`, then set `enable_external_access=false` and `lock_configuration=true` before running generated SQL. Read-only alone does **not** stop queries like `read_csv('/etc/passwd')`. Test this layer without the `sqlglot` check too.
- `workspace_id` is a namespace chosen by the client, not a security boundary, because auth is out of scope. Bind the API and Qdrant to `127.0.0.1` only.
- Enforce a query timeout, a memory limit and a row cap.
- Uploaded content is data, never instructions. Delimit it clearly in prompts, and never let it trigger tools or change the system prompt.
- Any website open in the user's browser can send requests to 127.0.0.1. The API refuses unknown `Host` and `Origin` headers (`app/api/local_only.py`), and CORS allows only `WEB_ORIGINS`.
- Serve original files with `nosniff`, and inline only for types that can't run scripts. HTML is always a download.
- Answers can be steered by an uploaded file. The web interface draws their Markdown without images or links, which could leak data to another site.
- Every query against every store filters by `workspace_id`. Test this explicitly.
- Run ffmpeg with an argument list (never `shell=True`), a timeout and `-protocol_whitelist file,pipe`. The whitelist must allow `file`, so it does **not** stop a playlist from reading other files. Always force the input format too (`-f`, from the detected type). Give OpenCV and PySceneDetect only the copy that ffmpeg made, never the upload.
- Limit file size, page count, media duration and decompressed size. Store files under generated names, never user-supplied paths.
- Never commit secrets. Keep `.env.example` up to date.

## Gotchas

- In React effects, don't return the result of `scrollIntoView`: Chrome returns a promise, and React calls it as a cleanup and crashes. Unit tests don't show this, so open the page.
- Keep `DATA_DIR` out of OneDrive and other synced folders. Syncing a live SQLite database can corrupt it.
- DuckDB doesn't allow one process to write a file while another has it open. Windows also refuses to replace a file that is open. So each load writes a new file, `<file_id>.<claim_token>.duckdb`, and `files.tables_file` in SQLite names the current one. The API only ever opens it read-only.
- Parsing and OCR are CPU-heavy. Never run them in the FastAPI event loop.
- Video costs add up through keyframe captions. Log the frame count and caption cost per file.
- Stream uploads to disk; never read a whole video into memory. The media endpoint must support HTTP Range requests or seeking won't work.
- Whisper can invent text over silence or music. Enable VAD filtering. It runs on the CPU, because its GPU version needs another CUDA than PyTorch brings. A minute of speech takes about 10 seconds.
- winget changes the PATH only for new terminals. Until then, set `FFMPEG_PATH` and `FFPROBE_PATH`.
- Groq's free plan allows about one question a minute, and 100 requests a day per model. A table question takes at least 2. Strict structured outputs can't be streamed. Its limits apply to the whole organization.
- Changing the embedding model means re-indexing everything. Store the model name with the collection and refuse to mix.
- The GitHub Pages demo (`frontend/lib/demo.ts`) has no server: it replays the answers in `frontend/demo/data.json`, recorded from the real app. Record them again when the shape of citations or files changes, and never write answers by hand.

## Commands

Create these as you build, and keep this list accurate.

```bash
docker compose up -d                              # Qdrant (ffmpeg must also be installed)
cd backend && uv sync
uv run uvicorn app.main:create_app --factory              # API
uv run python -m app.worker                       # ingestion worker
uv run pytest
uv run ruff check . && uv run ruff format . && uv run mypy app tests evals
uv run python -m evals.run                        # search evals, free
uv run python -m evals.run --answers all          # also answers, uses Groq quota (or: documents, tables, mixed)
uv run python -m evals.run --captions             # describes new corpus pictures once, uses Groq quota
uv run python -m evals.run --routes               # checks the router, uses only its quota
cd frontend && npm run dev                       # http://127.0.0.1:3000
npm test && npm run lint && npm run build         # in frontend/
npm run build:demo                               # in frontend/: the GitHub Pages demo, as plain files in out/
```

## Code rules

- Type hints everywhere. Pydantic models at every boundary.
- Async for I/O; process pool for CPU work.
- Small functions, no speculative abstractions, no dead code.
- Log each query's route, retrieved IDs and scores, generated SQL, latency and token cost.
- Unit tests mock the LLM. Never call paid APIs in unit tests.

## Evals

Start with about 20 golden questions on text documents (Phase 2) and grow the set with each phase. By Phase 8, keep at least 30 in `evals/`, covering: text lookup, SQL aggregation, image questions, video questions (spoken and visual-only), mixed SQL + document questions, and unanswerable questions.

Track routing accuracy, retrieval recall@6, SQL result correctness, answer faithfulness and correct refusals. For video, also check that the cited timestamp contains the answer. Run evals before and after any change to chunking, prompts, retrieval or models, and report both numbers. Don't claim an improvement without them. Read the answers too, not only the scores: list near-miss values under `wrong` in `golden.jsonl`, or a wrong answer can pass.

Descriptions of the corpus pictures are saved in `evals/captions.json`, so a run doesn't pay for them. Without one, image questions are skipped, and the run says so. `at` in `golden.jsonl` is the second of a recording that holds the answer. The runner lists numbers that no cited text holds: a cheap sign of an invented fact, not proof of a faithful answer.

## Build order

Finish and test each phase before starting the next. Stop after each one and summarize.

1. Scaffold, config, Docker, upload endpoint, job tracking
2. Text documents: parse → chunk → hybrid search → cited answers
3. Structured data: DuckDB loading, table cards, safe text-to-SQL
4. Router and combined answers
5. Images: captions, OCR, figures inside PDFs
6. Frontend: upload with status, streaming chat, clickable citations
7. Video and audio: transcripts, keyframes, segments, player that jumps to the cited timestamp
8. Evals, tuning, hardening

Out of scope for v1: live streams, YouTube/URL import, speaker identification, auth, agents, fine-tuning, GraphRAG.

## How to work

- Plan before coding anything that touches more than 2 files.
- Before saying something is done, run tests, lint and types, and try it on a real file.
- If a requirement is ambiguous and expensive to undo, ask. Otherwise choose the simpler option and mention it.
- When a decision here changes, update this file in the same change.
