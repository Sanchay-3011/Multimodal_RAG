from fastapi import APIRouter

from app.api.deps import SettingsDep, WorkspaceId, not_found
from app.api.schemas import JobOut
from app.storage import metadata
from app.storage.db import connect

router = APIRouter(prefix="/workspaces/{workspace_id}/jobs", tags=["jobs"])


@router.get("/{job_id}")
def get_job(workspace_id: WorkspaceId, job_id: str, settings: SettingsDep) -> JobOut:
    with connect(settings.db_path) as conn:
        job = metadata.get_job(conn, workspace_id, job_id)
    if job is None:
        raise not_found("Job")
    return JobOut.from_record(job)
