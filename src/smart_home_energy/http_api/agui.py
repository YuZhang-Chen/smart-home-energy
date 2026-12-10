"""Durable single-household conversation, per-frame AG-UI cursor expansion (CHAT-01), and SSE replay."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Iterator

from smart_home_energy.storage.repository import Repository

THREAD_ID = "home"
CARD_KINDS = {"task_card", "light_card", "tv_card", "curtain_card", "fan_card", "robot_vacuum_card"}


def input_text(body: dict) -> tuple[str, str, str]:
    """Read the final user message from an AG-UI RunAgentInput-shaped payload."""
    from ag_ui.core import RunAgentInput
    parsed = RunAgentInput.model_validate(body)
    body = parsed.model_dump(by_alias=True, exclude_none=True)
    thread_id = str(body.get("threadId") or THREAD_ID)
    run_id = str(body.get("runId") or "")
    messages = body.get("messages") or []
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", run_id):
        raise ValueError("AG-UI runId 格式不合法")
    if thread_id != THREAD_ID:
        raise ValueError("此家庭只支援單一持久化對話")
    user = next((item for item in reversed(messages) if item.get("role") == "user"), None)
    content = user.get("content") if user else None
    if isinstance(content, list):
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict) and part.get("type") == "text")
    if not isinstance(content, str) or not content.strip() or len(content) > 8000:
        raise ValueError("請輸入 1–8000 字的家庭需求")
    message_id = str((user or {}).get("id") or run_id)
    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", message_id):
        raise ValueError("AG-UI message id 格式不合法")
    return thread_id, run_id, message_id


def card_descriptor(payload: dict[str, Any]) -> dict[str, str]:
    """Build canonical tool-call metadata for any persisted assistant card payload."""
    kind = str(payload.get("kind") or "")
    tool_id = str(payload["tool_call_id"])
    if kind == "task_card":
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_task_card",
            "arguments": json.dumps(
                {"task_id": payload["task_id"], "version": payload["version"], "device_id": payload["device_id"]},
                separators=(",", ":"),
            ),
            "tool_content": "此為資料庫中已保存的設備計畫；執行仍須依核准卡片操作。",
        }
    if kind == "light_card":
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_light_card",
            "arguments": json.dumps({"request_id": payload["request_id"]}, separators=(",", ":")),
            "tool_content": "燈泡動作狀態以設備回報為準。",
        }
    if kind == "tv_card":
        args_obj: dict[str, Any] = {
            "device_id": payload.get("device_id", "tv-1"),
            "summary": payload.get("summary", ""),
        }
        if payload.get("request_id"):
            args_obj["request_id"] = payload["request_id"]
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_tv_card",
            "arguments": json.dumps(args_obj, separators=(",", ":")),
            "tool_content": "電視動作狀態以設備回報為準。",
        }
    if kind == "curtain_card":
        args_obj = {
            "device_id": payload.get("device_id", "curtain-1"),
            "summary": payload.get("summary", ""),
        }
        if payload.get("request_id"):
            args_obj["request_id"] = payload["request_id"]
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_curtain_card",
            "arguments": json.dumps(args_obj, separators=(",", ":")),
            "tool_content": "窗簾狀態與排程以設備回報為準。",
        }
    if kind == "fan_card":
        args_obj = {
            "device_id": payload.get("device_id", "fan-1"),
            "summary": payload.get("summary", ""),
        }
        if payload.get("request_id"):
            args_obj["request_id"] = payload["request_id"]
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_fan_card",
            "arguments": json.dumps(args_obj, separators=(",", ":")),
            "tool_content": "電風扇動作狀態以設備回報為準。",
        }
    if kind == "robot_vacuum_card":
        args_obj = {
            "device_id": payload.get("device_id", "robot-vacuum-1"),
            "summary": payload.get("summary", ""),
        }
        if payload.get("request_id"):
            args_obj["request_id"] = payload["request_id"]
        return {
            "kind": kind,
            "tool_call_id": tool_id,
            "tool_name": "render_robot_vacuum_card",
            "arguments": json.dumps(args_obj, separators=(",", ":")),
            "tool_content": "掃地機器人動作狀態以設備回報為準。",
        }
    raise ValueError(f"未知的卡片類型：{kind}")


def expand_for_storage(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand multi-frame card payloads into individual stored frames so each SSE frame gets a unique cursor (CHAT-01)."""
    kind = payload.get("kind")
    if kind in CARD_KINDS:
        desc = card_descriptor(payload)
        return [
            {
                "kind": "tool_call_start",
                "tool_call_id": desc["tool_call_id"],
                "tool_name": desc["tool_name"],
                "_card": payload,
            },
            {
                "kind": "tool_call_args",
                "tool_call_id": desc["tool_call_id"],
                "delta": desc["arguments"],
            },
            {
                "kind": "tool_call_end",
                "tool_call_id": desc["tool_call_id"],
            },
            {
                "kind": "tool_call_result",
                "tool_call_id": desc["tool_call_id"],
                "content": desc["tool_content"],
            },
        ]
    return [payload]


def extract_cards_from_events(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract canonical card descriptors from persisted events (supports both per-frame and legacy rows)."""
    descriptors: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for row in events:
        payload = row.get("payload") if isinstance(row, dict) else None
        if not isinstance(payload, dict):
            continue
        card_payload = payload.get("_card") if payload.get("kind") == "tool_call_start" else payload
        if isinstance(card_payload, dict) and card_payload.get("kind") in CARD_KINDS:
            desc = card_descriptor(card_payload)
            if desc["tool_call_id"] not in seen_ids:
                seen_ids.add(desc["tool_call_id"])
                descriptors.append(desc)
    return descriptors


def agui_event(payload: dict, thread_id: str, run_id: str):
    from ag_ui.core import (
        EventType, PROTOCOL_VERSION, CustomEvent, RunErrorEvent,
        RunFinishedEvent, RunStartedEvent, TextMessageContentEvent,
        TextMessageEndEvent, TextMessageStartEvent, ToolCallArgsEvent,
        ToolCallEndEvent, ToolCallResultEvent, ToolCallStartEvent,
    )
    kind = payload.get("kind")
    message_id = f"assistant:{run_id}"
    if kind == "started":
        return RunStartedEvent(type=EventType.RUN_STARTED, thread_id=thread_id, run_id=run_id, protocol_version=PROTOCOL_VERSION)
    if kind == "progress":
        return CustomEvent(type=EventType.CUSTOM, name="assistant_progress", value={"text": payload.get("text", "正在處理需求")})
    if kind == "finished":
        return TextMessageStartEvent(type=EventType.TEXT_MESSAGE_START, message_id=message_id, role="assistant")
    if kind == "content":
        return TextMessageContentEvent(type=EventType.TEXT_MESSAGE_CONTENT, message_id=message_id, delta=payload.get("text", ""))
    if kind == "message_end":
        return TextMessageEndEvent(type=EventType.TEXT_MESSAGE_END, message_id=message_id)
    if kind == "error":
        return RunErrorEvent(type=EventType.RUN_ERROR, message=payload.get("text", "家庭助理工作未完成"), code="agent_failed")
    # Per-frame stored tool events (CHAT-01)
    if kind == "tool_call_start":
        return ToolCallStartEvent(
            type=EventType.TOOL_CALL_START,
            tool_call_id=payload["tool_call_id"],
            tool_call_name=payload["tool_name"],
            parent_message_id=message_id,
        )
    if kind == "tool_call_args":
        return ToolCallArgsEvent(
            type=EventType.TOOL_CALL_ARGS,
            tool_call_id=payload["tool_call_id"],
            delta=payload["delta"],
        )
    if kind == "tool_call_end":
        return ToolCallEndEvent(
            type=EventType.TOOL_CALL_END,
            tool_call_id=payload["tool_call_id"],
        )
    if kind == "tool_call_result":
        tool_id = payload["tool_call_id"]
        return ToolCallResultEvent(
            type=EventType.TOOL_CALL_RESULT,
            message_id=f"tool:{tool_id}",
            tool_call_id=tool_id,
            content=payload["content"],
            role="tool",
        )
    # Backward-compatible expansion for legacy composite card rows
    if kind in CARD_KINDS:
        desc = card_descriptor(payload)
        tool_id = desc["tool_call_id"]
        return [
            ToolCallStartEvent(type=EventType.TOOL_CALL_START, tool_call_id=tool_id, tool_call_name=desc["tool_name"], parent_message_id=message_id),
            ToolCallArgsEvent(type=EventType.TOOL_CALL_ARGS, tool_call_id=tool_id, delta=desc["arguments"]),
            ToolCallEndEvent(type=EventType.TOOL_CALL_END, tool_call_id=tool_id),
            ToolCallResultEvent(type=EventType.TOOL_CALL_RESULT, message_id=f"tool:{tool_id}", tool_call_id=tool_id, content=desc["tool_content"], role="tool"),
        ]
    if kind == "done":
        return RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id=thread_id, run_id=run_id)
    return CustomEvent(type=EventType.CUSTOM, name="assistant_event", value=payload)


def event_stream(repo: Repository, run_id: str, after: int = 0) -> Iterator[str]:
    """Replay durable AG-UI events and tail them until this run is terminal."""
    from ag_ui.encoder import EventEncoder
    encoder = EventEncoder()
    cursor = max(0, after)
    idle = 0
    while True:
        run = repo.assistant_run(run_id)
        if run is None:
            yield "event: error\ndata: {\"detail\":\"找不到對話工作\"}\n\n"
            return
        rows = repo.assistant_events(run_id, cursor)
        for row in rows:
            cursor = row["sequence"]
            frames = agui_event(row["payload"], run["thread_id"], run_id)
            if not isinstance(frames, list):
                frames = [frames]
            for frame in frames:
                yield f"id: {cursor}\n{encoder.encode(frame)}"
        if run["status"] in {"completed", "needs_details", "partial_success", "failed"} and not rows:
            if not repo.assistant_events(run_id, cursor):
                yield ": keep-alive\n\n"
                return
        idle += 1
        if idle % 60 == 0:
            yield ": keep-alive\n\n"
        time.sleep(.25)


def queue_run(repo: Repository, body: dict) -> tuple[str, bool]:
    thread_id, run_id, message_id = input_text(body)
    user = next(item for item in reversed(body.get("messages", [])) if item.get("role") == "user")
    content = user.get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict) and part.get("type") == "text")
    content = content.strip()
    root_id = run_id
    existing = repo.assistant_run(run_id)
    if existing:
        if existing["message_id"] != message_id:
            raise ValueError("runId 已用於其他對話工作")
        messages = repo.assistant_messages(thread_id)
        saved = next((item for item in messages if item["id"] == message_id), None)
        if not saved or saved["content"] != content:
            raise ValueError("相同識別碼的訊息內容不一致")
        return run_id, False
    previous = repo.assistant_run_for_message(thread_id, message_id)
    if previous:
        messages = repo.assistant_messages(thread_id)
        saved = next((item for item in messages if item["id"] == message_id), None)
        if not saved or saved["content"] != content:
            raise ValueError("相同識別碼的訊息內容不一致")
        return previous["id"], False
    with repo.transaction():
        with repo.transaction() as db:
            busy = db.execute("SELECT id FROM assistant_runs WHERE status IN ('pending','running') LIMIT 1").fetchone()
        if busy:
            raise RuntimeError("家庭助理正在處理上一筆需求，請稍候再送出")
        request_id = f"assistant:{root_id}"
        repo.create_assistant_run(run_id, thread_id, message_id, root_id, content.strip())
        repo.append_assistant_event(run_id, {"kind": "started"})
        repo.append_assistant_event(run_id, {"kind": "progress", "text": "已收到需求，正在交由家庭 Agent 處理"})
        repo.submit(request_id, "create_household", {"text": content.strip(), "root_id": root_id})
    return run_id, True
