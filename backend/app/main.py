import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.api import chat, chats, files, jobs
from app.api.body_limit import BodyLimitMiddleware
from app.api.deps import SettingsDep, VectorsDep
from app.api.local_only import LocalOnlyMiddleware
from app.api.schemas import ErrorDetail, ErrorResponse, Health
from app.config import MIB, Settings
from app.ingestion.upload import UploadRejected, too_large
from app.services import Services, create_services
from app.storage.chats import stop_unfinished
from app.storage.db import connect, init_db, transaction
from app.storage.file_store import FileStore
from app.storage.vectors import IndexUnavailable

# The body limit covers the multipart wrapper too, so leave room for it. The exact
# file size is checked while the upload is saved.
MULTIPART_OVERHEAD_BYTES = MIB

logger = logging.getLogger(__name__)

_ERROR_CODES = {404: "not_found", 405: "method_not_allowed"}


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status)


def create_app(
    settings: Settings | None = None,
    build_services: Callable[[Settings], Services] = create_services,
) -> FastAPI:
    # Uvicorn only sets up its own logs. Show ours, but only warnings from libraries.
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("app").setLevel(logging.INFO)
    settings = settings or Settings()
    store = FileStore(settings.data_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store.create_dirs()
        init_db(settings.db_path)
        with transaction(settings.db_path) as conn:
            stop_unfinished(conn)
        services = await asyncio.to_thread(build_services, settings)
        app.state.services = services
        yield
        await services.llm.close()

    app = FastAPI(title="Multimodal RAG", lifespan=lifespan)
    app.add_middleware(
        BodyLimitMiddleware, max_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES
    )
    app.add_middleware(LocalOnlyMiddleware, origins=settings.web_origins)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.web_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
    )
    app.state.settings = settings
    app.state.store = store
    app.include_router(files.router)
    app.include_router(jobs.router)
    app.include_router(chat.router)
    app.include_router(chats.router)

    @app.get("/health")
    def health(settings: SettingsDep, vectors: VectorsDep) -> Health:
        with connect(settings.db_path) as conn:
            conn.execute("SELECT count(*) FROM jobs")
        if vectors.is_reachable():
            return Health(status="ok", qdrant="ok")
        return Health(status="degraded", qdrant="unreachable")

    @app.exception_handler(UploadRejected)
    async def upload_rejected(_: Request, exc: UploadRejected) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

    @app.exception_handler(IndexUnavailable)
    async def index_unavailable(_: Request, exc: IndexUnavailable) -> JSONResponse:
        logger.error("%s", exc)
        return _error(
            503, "index_unavailable", "The search index is not available. Is Qdrant running?"
        )

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        if exc.status_code == 413:
            rejected = too_large(settings)
            return _error(rejected.status, rejected.code, rejected.message)
        code = _ERROR_CODES.get(exc.status_code, "bad_request")
        return _error(exc.status_code, code, str(exc.detail))

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        return _error(422, "invalid_request", problems)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Starlette re-raises after this response, so the server logs the traceback.
        return _error(500, "internal_error", "Something went wrong on the server.")

    return app
