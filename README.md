# Multimodal RAG

Upload structured and unstructured files, then ask questions about them with cited answers.
The full design is in [CLAUDE.md](CLAUDE.md).

**Status: all 8 phases are built.** The checks that need real Groq answers are still open, see
[GROQ_CHECKS.md](GROQ_CHECKS.md). Ask questions about PDF, DOCX, PPTX, HTML, Markdown and text files, and get
answers with checked citations. Ask about CSV, Excel, Parquet and JSON files, and get answers
worked out with SQL, together with the query and its result. A router picks documents, tables or
both for each question. Ask about PNG, JPEG, WebP and GIF images, and figures inside documents: a
vision model describes each one, and the answer model looks at the image itself. Ask about
video and audio too: speech is written down on your computer, slides and scenes are described, and
each source plays from the cited moment.

## Requirements

- [uv](https://docs.astral.sh/uv/), which installs Python 3.12 if needed
- Docker, for Qdrant
- A [Groq API key](https://console.groq.com/keys), for chat answers and for describing images
- [ffmpeg](https://ffmpeg.org/download.html), for video and audio (`winget install Gyan.FFmpeg`, then open a
  new terminal)
- Node.js 24, for the web interface
- About 10 GB of free disk space. An NVIDIA GPU is optional but makes search much faster.

## Run

```bash
docker compose up -d
cp .env.example .env                                # then set GROQ_API_KEY in .env
cd backend
uv sync
uv run uvicorn app.main:create_app --factory        # API on http://127.0.0.1:8000, docs at /docs
uv run python -m app.worker                         # in a second terminal, also from backend/
```

Then, in a third terminal, start the web interface and open http://127.0.0.1:3000:

```bash
cd frontend
npm install
npm run dev
```

To use another address for the API, set `NEXT_PUBLIC_API_URL` for the web interface, and list the
address of the web interface in `WEB_ORIGINS` in `.env`.

The first start downloads the embedding and reranking models (about 3.5 GB), and the first PDF
downloads Docling's layout and OCR models. The first video or audio file downloads the speech model
(about 480 MB). If `uv sync` times out on a slow connection, set
`UV_HTTP_TIMEOUT=600` and run it again.

Data goes to `~/.multimodal_rag`. Keep it out of OneDrive and similar synced folders.

**What leaves your computer:** each question, recent chat history and the few best-matching
passages go to Groq. For tables, it is the column names, a few sample values per column, and the
rows of the query result (up to 50). Every image you upload, and up to 10 figures per document and 12
pictures per video, go to Groq once to be described, and again when a question is about them. Other whole files, embeddings
and searches stay local.

There is no authentication. Workspaces keep files apart but do not protect them, so don't
expose the API beyond your own machine. The API refuses requests from other websites and answers
only at `127.0.0.1` and `localhost`.

## Try the API without the web interface

In PowerShell, use `curl.exe` instead of `curl`.

```bash
curl -F "file=@report.pdf" http://127.0.0.1:8000/workspaces/demo/files
curl http://127.0.0.1:8000/workspaces/demo/jobs/JOB_ID
curl http://127.0.0.1:8000/workspaces/demo/files
curl -N http://127.0.0.1:8000/workspaces/demo/chat -H "Content-Type: application/json" -d "{\"question\": \"What is this about?\"}"
curl -N http://127.0.0.1:8000/workspaces/demo/chat -H "Content-Type: application/json" -d "{\"question\": \"What were total sales in March?\", \"source\": \"tables\"}"
curl -X DELETE http://127.0.0.1:8000/workspaces/demo/files/FILE_ID
```

The chat reply is a stream of events: `text`, `citation`, then `done` with a status, or `error`.
The status is `answered`, `no_evidence` (your files don't say) or `unsupported` (an answer came
back without a valid citation, so don't trust it).

Add `"file_ids": ["FILE_ID"]` to answer from some files only, and `"chat_id"` with a new UUID to save the
exchange. Saved chats are at `/workspaces/demo/chats`. Deleting a file does not delete what saved chats
quoted from it; delete the chat for that.

`source` is `auto` (the default), `documents` or `tables`. A table citation holds the files, the SQL that
ran and the rows it returned, so you can check the numbers yourself. The files list shows how each
table was read: its columns, types, and any title or total rows that were left out.

A job moves from `queued` to `processing`, then to `ready` or `failed` with a reason. If the
worker dies mid-job, the job is picked up again about 30 seconds later, up to 3 attempts.

## Check

```bash
cd backend
uv run pytest                    # skips vector store tests without Qdrant, and video tests without ffmpeg
uv run ruff check . && uv run ruff format --check . && uv run mypy app tests evals
uv run python -m evals.run       # search quality on the golden questions, free
uv run python -m evals.run --answers all    # also answers, uses Groq quota (or: documents, tables, mixed)
uv run python -m evals.run --captions       # describe new test pictures once, uses Groq quota
cd ../frontend
npm test && npm run lint && npm run build
```
