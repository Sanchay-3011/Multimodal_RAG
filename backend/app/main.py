from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.api import files, jobs
from app.api.body_limit import BodyLimitMiddleware
from app.api.deps import SettingsDep
from app.api.schemas import ErrorDetail, ErrorResponse, Health
from app.config import MIB, Settings
from app.ingestion.upload import UploadRejected, too_large
from app.storage.db import connect, init_db
from app.storage.file_store import FileStore

# The body limit covers the multipart wrapper too, so leave room for it. The exact
# file size is checked while the upload is saved.
MULTIPART_OVERHEAD_BYTES = MIB

_ERROR_CODES = {404: "not_found", 405: "method_not_allowed"}


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse(error=ErrorDetail(code=code, message=message))
    return JSONResponse(body.model_dump(), status_code=status)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    store = FileStore(settings.data_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        store.create_dirs()
        init_db(settings.db_path)
        yield

    app = FastAPI(title="Multimodal RAG", lifespan=lifespan)
    app.add_middleware(
        BodyLimitMiddleware, max_bytes=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES
    )
    app.state.settings = settings
    app.state.store = store
    app.include_router(files.router)
    app.include_router(jobs.router)

    @app.get("/health")
    def health(settings: SettingsDep) -> Health:
        with connect(settings.db_path) as conn:
            conn.execute("SELECT count(*) FROM jobs")
        return Health(status="ok")

    @app.exception_handler(UploadRejected)
    async def upload_rejected(_: Request, exc: UploadRejected) -> JSONResponse:
        return _error(exc.status, exc.code, exc.message)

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


app = create_app()
