"""Saved chats. The chat route writes them while it answers."""

from fastapi import APIRouter

from app.api.deps import SettingsDep, WorkspaceId, not_found
from app.api.schemas import ChatList, ChatOut, ChatSummary, SavedTurn
from app.storage import chats
from app.storage.db import connect, transaction

router = APIRouter(prefix="/workspaces/{workspace_id}/chats", tags=["chats"])


@router.get("")
def list_chats(workspace_id: WorkspaceId, settings: SettingsDep) -> ChatList:
    with connect(settings.db_path) as conn:
        found = chats.list_chats(conn, workspace_id)
    return ChatList(chats=[ChatSummary.model_validate(chat) for chat in found])


@router.get("/{chat_id}")
def get_chat(workspace_id: WorkspaceId, chat_id: str, settings: SettingsDep) -> ChatOut:
    with connect(settings.db_path) as conn:
        turns = chats.get_turns(conn, workspace_id, chat_id)
    if not turns:
        raise not_found("Chat")
    return ChatOut(id=chat_id, turns=[SavedTurn.model_validate(turn) for turn in turns])


@router.delete("/{chat_id}", status_code=204)
def delete_chat(workspace_id: WorkspaceId, chat_id: str, settings: SettingsDep) -> None:
    with transaction(settings.db_path) as conn:
        if not chats.delete_chat(conn, workspace_id, chat_id):
            raise not_found("Chat")
