from typing import Annotated, cast

from fastapi import Depends, HTTPException, Path, Request

from app.config import Settings
from app.generation.answer import Answerer
from app.storage.file_store import FileStore
from app.storage.vectors import VectorStore

WorkspaceId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


def _settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _store(request: Request) -> FileStore:
    return cast(FileStore, request.app.state.store)


def _vectors(request: Request) -> VectorStore:
    return cast(VectorStore, request.app.state.services.vectors)


def _answerer(request: Request) -> Answerer:
    return cast(Answerer, request.app.state.services.answerer)


SettingsDep = Annotated[Settings, Depends(_settings)]
StoreDep = Annotated[FileStore, Depends(_store)]
VectorsDep = Annotated[VectorStore, Depends(_vectors)]
AnswererDep = Annotated[Answerer, Depends(_answerer)]


def not_found(what: str) -> HTTPException:
    return HTTPException(404, f"{what} not found.")
