from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from auth_routes import get_current_user
from db import database

router = APIRouter(prefix="/chat", tags=["Conversations"])
chat_turns = database["chat_turns"]
conversation_metadata = database["conversation_metadata"]

CONVERSATION_LIST_LIMIT = 50
TITLE_LENGTH = 60


class ConversationSummary(BaseModel):
    id: str | None
    title: str
    updated_at: datetime
    pinned: bool = False


def conversation_key(value: str) -> str | None:
    return None if value == "earlier" else value


def metadata_key(user_id: str, conversation_id: str | None) -> str:
    return f"{user_id}:{conversation_id or 'earlier'}"


@router.get("/conversations")
def list_conversations(
    user: dict = Depends(get_current_user),
) -> list[ConversationSummary]:
    pipeline = [
        {"$match": {"user_id": user["uid"]}},
        {"$sort": {"created_at": -1, "_id": -1}},
        {
            "$group": {
                "_id": {"$ifNull": ["$conversation_id", None]},
                "first_message": {"$last": "$message"},
                "updated_at": {"$first": "$created_at"},
                "latest_turn_id": {"$first": "$_id"},
            }
        },
        {"$sort": {"updated_at": -1, "latest_turn_id": -1}},
        {"$limit": CONVERSATION_LIST_LIMIT},
    ]

    try:
        rows = list(chat_turns.aggregate(pipeline))
        metadata = {
            row["_id"]: row
            for row in conversation_metadata.find(
                {"user_id": user["uid"]},
                {"_id": 1, "pinned_at": 1},
            )
        }
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not load conversations.",
        ) from exc

    conversations = []

    for row in rows:
        title = " ".join(row["first_message"].split())[:TITLE_LENGTH]
        if row["_id"] is None:
            title = "Earlier chat"

        conversations.append(
            ConversationSummary(
                id=row["_id"],
                title=title or "Untitled chat",
                updated_at=row["updated_at"],
                pinned=metadata_key(user["uid"], row["_id"]) in metadata,
            )
        )

    return sorted(
        conversations,
        key=lambda conversation: (
            not conversation.pinned,
            -conversation.updated_at.timestamp(),
        ),
    )


@router.patch("/conversations/{conversation_id}/pin")
def toggle_conversation_pin(
    conversation_id: str,
    user: dict = Depends(get_current_user),
) -> dict[str, bool]:
    key = conversation_key(conversation_id)
    metadata_id = metadata_key(user["uid"], key)

    try:
        existing = conversation_metadata.find_one(
            {"_id": metadata_id, "user_id": user["uid"]},
            {"_id": 1},
        )
        if existing:
            conversation_metadata.delete_one({"_id": metadata_id})
            pinned = False
        else:
            conversation_metadata.insert_one(
                {
                    "_id": metadata_id,
                    "user_id": user["uid"],
                    "conversation_id": key,
                    "pinned_at": datetime.now(timezone.utc),
                }
            )
            pinned = True
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not update the conversation.",
        ) from exc

    return {"pinned": pinned}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    user: dict = Depends(get_current_user),
) -> dict[str, bool]:
    key = conversation_key(conversation_id)

    try:
        result = chat_turns.delete_many(
            {"user_id": user["uid"], "conversation_id": key}
        )
        conversation_metadata.delete_one(
            {"_id": metadata_key(user["uid"], key), "user_id": user["uid"]}
        )
    except PyMongoError as exc:
        raise HTTPException(
            status_code=503,
            detail="Could not delete the conversation.",
        ) from exc

    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    return {"deleted": True}