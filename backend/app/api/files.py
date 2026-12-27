"""File routes. They are plain functions, so FastAPI runs their disk and database
work in a thread pool instead of the event loop."""

from fastapi import APIRouter, Response, UploadFile

from app.api.deps import SettingsDep, StoreDep, WorkspaceId, not_found
from app.api.schemas import FileList, FileOut, UploadAccepted
from app.ingestion.upload import accept_upload
from app.storage import metadata
from app.storage.db import connect, transaction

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


@router.delete("/{file_id}", status_code=204)
def delete_file(
    workspace_id: WorkspaceId, file_id: str, settings: SettingsDep, store: StoreDep
) -> None:
    with transaction(settings.db_path) as conn:
        deleted = metadata.delete_file(conn, workspace_id, file_id)
    if not deleted:
        raise not_found("File")
    store.delete_raw(file_id)
