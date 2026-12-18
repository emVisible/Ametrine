"""Isla 线程与 PA Task 的持久关联：确认派发后回写原 TaskSpec 消息的 turn.task_id。"""

from __future__ import annotations

from uuid import UUID

from src.models import Conversation, Message, User


async def link_task_to_isla_message(
    relation_db, user: User, origin: dict | None, task_id
) -> bool:
    origin = origin or {}
    thread_id = origin.get("thread_id")
    message_id = origin.get("thread_message_id")
    if not thread_id or not message_id:
        return False
    try:
        conv_uuid = UUID(str(thread_id))
        msg_uuid = UUID(str(message_id))
    except (TypeError, ValueError):
        return False
    conv = await relation_db.get(Conversation, conv_uuid)
    msg = await relation_db.get(Message, msg_uuid)
    if (
        conv is None
        or msg is None
        or conv.user_id != user.id
        or msg.conversation_id != conv.id
        or conv.mode != "isla"
    ):
        return False
    meta = dict(msg.meta or {})
    turn = dict(meta.get("turn") or {})
    turn["task_id"] = str(task_id)
    meta["turn"] = turn
    msg.meta = meta
    await relation_db.commit()
    return True
