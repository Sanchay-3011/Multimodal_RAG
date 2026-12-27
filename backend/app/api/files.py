"""File routes. They are plain functions, so FastAPI runs their disk and database
work in a thread pool instead of the event loop."""

import logging

from fastapi import APIRouter, Response, UploadFile
from fastapi.responses import FileResponse

from app.api.deps import SettingsDep, StoreDep, VectorsDep, WorkspaceId, not_found
from app.api.schemas import FileList, FileOut, UploadAccepted
from app.ingestion.upload import accept_upload
from app.storage import metadata
from app.storage.db import connect, transaction
from app.storage.vectors import IndexUnavailable

logger = logging.getLogger(__name__)

# An uploaded HTML page would run its scripts with access to this API, so it is not here.
INLINE_TYPES = {
    "pdf": "application/pdf",
    "mp4": "video/mp4",
    "mov": "video/mp4",  # the same container, and browsers refuse the QuickTime type
    "mkv": "video/webm",  # likewise
    "webm": "video/webm",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
}

router = APIRouter(prefix="/workspaces/{workspace_id}/files", tags=["files"])


@router.post("", status_code=202)
def upload_file(
    workspace_id: WorkspaceId,
    file: UploadFile,
    response: Response,
    settings: SettingsDep,
    store: StoreDep,
) -> UploadAccepted:
    result = accept_upload(settings, store, workspace_id, file.filename or "", file.file)
    if result.duplicate:
        response.status_code = 200
    return UploadAccepted(
        job_id=result.job.id,
        file_id=result.job.file_id,
        state=result.job.state,
        duplicate=result.duplicate,
    )


@router.get("")
def list_files(workspace_id: WorkspaceId, settings: SettingsDep) -> FileList:
    with connect(settings.db_path) as conn:
        conn.execute("BEGIN")  # one snapshot, so a concurrent delete can't split file and job
        return FileList(
            files=[
                FileOut.from_records(file, metadata.latest_job(conn, workspace_id, file.id))
                for file in metadata.list_files(conn, workspace_id)
            ]
        )


@router.get("/{file_id}")
def get_file(workspace_id: WorkspaceId, file_id: str, settings: SettingsDep) -> FileOut:
    with connect(settings.db_path) as conn:
        conn.execute("BEGIN")
        file = metadata.get_file(conn, workspace_id, file_id)
        if file is None:
            raise not_found("File")
        return FileOut.from_records(file, metadata.latest_job(conn, workspace_id, file_id))


@router.get("/{file_id}/content", response_class=FileResponse)
def get_content(
    workspace_id: WorkspaceId, file_id: str, settings: SettingsDep, store: StoreDep
) -> FileResponse:
    """Serve the original file. Only types that can't run scripts open in the browser."""
    with connect(settings.db_path) as conn:
        file = metadata.get_file(conn, workspace_id, file_id)
    if file is None or not store.raw_path(file_id).exists():
        raise not_found("File")
    inline = INLINE_TYPES.get(file.detected_type or "")
    return FileResponse(
        store.raw_path(file_id),
        media_type=inline or "application/octet-stream",
        filename=file.file_name,
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/{file_id}/images/{name}", response_class=FileResponse)
def get_image(
    workspace_id: WorkspaceId,
    file_id: str,
    name: str,
    settings: SettingsDep,
    store: StoreDep,
) -> FileResponse:
    """Serve an uploaded image, or a figure from a document, as a JPEG."""
    with connect(settings.db_path) as conn:
        file = metadata.get_file(conn, workspace_id, file_id)
    if file is None or not file.images_prefix:
        raise not_found("Image")
    number = name.removeprefix(f"{file.images_prefix}.").removesuffix(".jpg")
    # Build the name again from checked parts, so that it can't point anywhere else.
    if not (number.isascii() and number.isdigit()):
        raise not_found("Image")
    path = store.images_path(f"{file.images_prefix}.{int(number)}.jpg")
    if path.name != name or not path.exists():
        raise not_found("Image")
    return FileResponse(path, media_type="image/jpeg")


@router.delete("/{file_id}", status_code=204)
def delete_file(
    workspace_id: WorkspaceId,
    file_id: str,
    settings: SettingsDep,
    store: StoreDep,
    vectors: VectorsDep,
) -> None:
    with connect(settings.db_path) as conn:
        if metadata.get_file(conn, workspace_id, file_id) is None:
            raise not_found("File")
    # Chunks go first: if Qdrant is down, the file stays and the delete can be retried.
    vectors.delete_file(workspace_id, file_id)
    with transaction(settings.db_path) as conn:
        deleted = metadata.delete_file(conn, workspace_id, file_id)
    if not deleted:
        raise not_found("File")
    store.delete_raw(file_id)
    store.delete_derived(f"{file_id}.")
    store.delete_work(file_id)
    try:
        # The worker may have finished indexing between the two deletes above.
        vectors.delete_file(workspace_id, file_id)
    except IndexUnavailable:
        logger.warning("could not check for late chunks of file_id=%s", file_id)
