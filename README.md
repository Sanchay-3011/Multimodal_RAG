# Multimodal RAG

Upload structured and unstructured files, then ask questions about them with cited answers.
The full design is in [CLAUDE.md](CLAUDE.md).

**Status: Phase 1.** Files can be uploaded, checked, tracked and deleted. Parsing, search and
chat are not built yet.

## Requirements

- [uv](https://docs.astral.sh/uv/), which installs Python 3.12 if needed
- Docker, for Qdrant (nothing uses it until Phase 2)

## Run

```bash
docker compose up -d
cd backend
uv sync
uv run uvicorn app.main:app --reload    # API on http://127.0.0.1:8000, docs at /docs
uv run python -m app.worker             # in a second terminal, also from backend/
```

Settings are optional. To change them, copy `.env.example` to `.env` in the project root.
Data goes to `~/.multimodal_rag`. Keep it out of OneDrive and similar synced folders.

There is no authentication. Workspaces keep files apart but do not protect them, so don't
expose the API beyond your own machine.

## Try it

In PowerShell, use `curl.exe` instead of `curl`.

```bash
curl -F "file=@report.pdf" http://127.0.0.1:8000/workspaces/demo/files
curl http://127.0.0.1:8000/workspaces/demo/jobs/JOB_ID
curl http://127.0.0.1:8000/workspaces/demo/files
curl -X DELETE http://127.0.0.1:8000/workspaces/demo/files/FILE_ID
```

A job moves from `queued` to `processing`, then to `ready` or `failed` with a reason. If the
worker dies mid-job, the job is picked up again about 30 seconds later, up to 3 attempts.

## Check

```bash
cd backend
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy app tests
```
