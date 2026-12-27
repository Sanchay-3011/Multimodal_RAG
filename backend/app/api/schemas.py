from typing import Literal

from pydantic import BaseModel, Field

from app.generation.answer import SourceKind
from app.ingestion.document import TableInfo
from app.storage.metadata import FileRecord, JobRecord, JobState


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class JobOut(BaseModel):
    id: str
    file_id: str
    state: JobState
    error: ErrorDetail | None
    attempts: int
    created_at: int
    started_at: int | None
    finished_at: int | None

    @classmethod
    def from_record(cls, job: JobRecord) -> "JobOut":
        error = (
            ErrorDetail(code=job.error_code, message=job.error_message)
            if job.error_code and job.error_message
            else None
        )
        return cls(
            id=job.id,
            file_id=job.file_id,
            state=job.state,
            error=error,
            attempts=job.attempts,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )


class FileOut(BaseModel):
    id: str
    file_name: str
    size_bytes: int
    sha256: str
    detected_type: str | None
    page_count: int | None
    chunk_count: int | None
    tables: list[TableInfo] | None
    created_at: int
    job: JobOut

    @classmethod
    def from_records(cls, file: FileRecord, job: JobRecord) -> "FileOut":
        return cls(
            id=file.id,
            file_name=file.file_name,
            size_bytes=file.size_bytes,
            sha256=file.sha256,
            detected_type=file.detected_type,
            page_count=file.page_count,
            chunk_count=file.chunk_count,
            tables=file.tables,
            created_at=file.created_at,
            job=JobOut.from_record(job),
        )


class FileList(BaseModel):
    files: list[FileOut]


class UploadAccepted(BaseModel):
    job_id: str
    file_id: str
    state: JobState
    duplicate: bool


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    qdrant: Literal["ok", "unreachable"]


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # Which files to use. The automatic choice replaces this later.
    source: SourceKind = "documents"
    history: list[ChatTurn] = Field(default=[], max_length=50)
