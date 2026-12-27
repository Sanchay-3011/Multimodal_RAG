from typing import Annotated, cast

from fastapi import Depends, HTTPException, Path, Request

from app.config import Settings
from app.storage.file_store import FileStore

WorkspaceId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def _settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _store(request: Request) -> FileStore:
    return cast(FileStore, request.app.state.store)


SettingsDep = Annotated[Settings, Depends(_settings)]
StoreDep = Annotated[FileStore, Depends(_store)]


def not_found(what: str) -> HTTPException:
    return HTTPException(404, f"{what} not found.")
