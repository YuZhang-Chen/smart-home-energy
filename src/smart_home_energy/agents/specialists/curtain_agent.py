"""Curtain specialist agent with MCP-first tool execution, durable queueing, and schedule management."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import inspect
import json
import re
from typing import Any
from uuid import uuid4

from smart_home_energy.core.domain import encode, utcnow
from smart_home_energy.devices.curtain.domain import CURTAIN_ID
from smart_home_energy.devices.curtain.service import (
    _logical_now,
    create_schedule_entry,
    delete_schedule_entry,
    is_fresh_in_repo,
    list_schedules_data,
    parse_curtain_command,
    set_schedule_enabled_entry,
)


class CurtainTools:
    """Device-scoped tools for Curtain Agent (`curtain-1` only). Motion actions enqueue; schedules write to repo."""

    ALLOWED_TOOLS = {
        "get_curtain_context",
        "set_curtain_position",
        "stop_curtain_movement",
        "schedule_curtain",
        "delete_curtain_schedule",
        "set_curtain_schedule_enabled",
    }

    def __init__(self, repo, root_id: str, original_text: str):
        self.repo = repo
        self.root_id = root_id
        self.original_text = original_text

    def get_curtain_context(self) -> dict[str, object]:
        state, is_fresh = is_fresh_in_repo(self.repo, utcnow())
        current_schedules = list_schedules_data(self.repo)
        logical_now = _logical_now(self.repo).isoformat() if self.repo is not None else datetime.now().astimezone().isoformat()
        clock_speed = self.repo.clock().speed if self.repo is not None else 1.0
        return {
            "device_id": CURTAIN_ID,
            "state": state,
            "fresh": is_fresh,
            "schedules": current_schedules,
            "logical_now": logical_now,
            "clock_speed": clock_speed,
            "position_meaning": "0% 為全關（遮光），50% 為半開，100% 為全開（完全拉開透光）",
            "scope": "只能依使用者需求提交客廳智慧窗簾 curtain-1 控制至佇列與管理其每日排程",
        }

    def set_curtain_position(
        self,
        device_id: str = CURTAIN_ID,
        position: float = 100.0,
        duration_seconds: float = 2.0,
    ) -> dict[str, object]:
        if device_id != CURTAIN_ID:
            raise ValueError("Curtain Agent 只能控制 curtain-1")
        if type(position) is bool or not isinstance(position, (int, float)) or not 0 <= float(position) <= 100:
            raise ValueError("窗簾位置須為 0～100 之間的百分比數值")
        if type(duration_seconds) is bool or not isinstance(duration_seconds, (int, float)) or not 0 <= float(duration_seconds) <= 120:
            raise ValueError("移動秒數須為 0～120")

        _state, is_fresh = is_fresh_in_repo(self.repo, utcnow())
        if not is_fresh:
            raise ValueError("目前沒有收到新鮮的窗簾狀態，尚未送出指令；請確認窗簾與 MQTT／Matter 連線。")

        payload = {
            "device_id": CURTAIN_ID,
            "position": float(position),
            "duration_seconds": float(duration_seconds),
            "source": "Curtain Agent",
            "authorization_ref": f"household:{self.root_id}",
        }
        request_id = sha256(f"{self.root_id}:{CURTAIN_ID}".encode()).hexdigest()
        self.repo.submit(request_id, "curtain_position", payload)
        return {
            "request_id": request_id,
            "status": "pending",
            "device_id": CURTAIN_ID,
            "target": {"position": float(position), "duration_seconds": float(duration_seconds)},
            "message": "客廳窗簾設定已排入控制佇列，等待設備回報確認",
        }

    def stop_curtain_movement(self, device_id: str = CURTAIN_ID) -> dict[str, object]:
        if device_id != CURTAIN_ID:
            raise ValueError("Curtain Agent 只能控制 curtain-1")
        _state, is_fresh = is_fresh_in_repo(self.repo, utcnow())
        if not is_fresh:
            raise ValueError("目前沒有收到新鮮的窗簾狀態，尚未送出停止指令；請確認窗簾與 MQTT／Matter 連線。")

        payload = {
            "device_id": CURTAIN_ID,
            "source": "Curtain Agent",
            "authorization_ref": f"household:{self.root_id}",
        }
        request_id = sha256(f"{self.root_id}:{CURTAIN_ID}".encode()).hexdigest()
        self.repo.submit(request_id, "curtain_stop", payload)
        return {
            "request_id": request_id,
            "status": "pending",
            "device_id": CURTAIN_ID,
            "message": "客廳窗簾停止指令已排入控制佇列，等待設備回報確認",
        }

    def schedule_curtain(
        self,
        device_id: str = CURTAIN_ID,
        time: str = "07:00",
        position: float = 100.0,
        enabled: bool = True,
    ) -> dict[str, object]:
        if device_id != CURTAIN_ID:
            raise ValueError("Curtain Agent 只能控制 curtain-1")
        if not isinstance(time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", time):
            raise ValueError("排程時間格式須為 HH:MM（24 小時制）")
        if type(position) is bool or not isinstance(position, (int, float)) or not 0 <= float(position) <= 100:
            raise ValueError("排程窗簾位置須為 0～100")
        created = create_schedule_entry(
            time,
            float(position),
            enabled=bool(enabled),
            repo=self.repo,
            source="Curtain Agent",
            authorization_ref=f"household:{self.root_id}",
        )
        target = round(float(position))
        return {
            "device_id": CURTAIN_ID,
            "schedule": created,
            "message": f"已為客廳窗簾新增每日 {time} 排程（目標位置 {target}%）。",
        }

    def delete_curtain_schedule(
        self,
        device_id: str = CURTAIN_ID,
        schedule_id: str | None = None,
        time: str | None = None,
        delete_all: bool = False,
    ) -> dict[str, object]:
        if device_id != CURTAIN_ID:
            raise ValueError("Curtain Agent 只能控制 curtain-1")
        if type(delete_all) is not bool:
            raise ValueError("delete_all 須為布林值")
        try:
            removed = delete_schedule_entry(
                schedule_id=schedule_id,
                time_str=time,
                delete_all=delete_all,
                repo=self.repo,
                source="Curtain Agent",
                authorization_ref=f"household:{self.root_id}",
            )
        except KeyError as err:
            raise ValueError(str(err).strip("'\"")) from err
        times = "、".join(item["time"] for item in removed)
        return {
            "device_id": CURTAIN_ID,
            "deleted": removed,
            "schedules": list_schedules_data(self.repo),
            "message": f"已刪除客廳窗簾排程（{times}）。",
        }

    def set_curtain_schedule_enabled(
        self,
        device_id: str = CURTAIN_ID,
        enabled: bool | None = False,
        schedule_id: str | None = None,
        time: str | None = None,
    ) -> dict[str, object]:
        if device_id != CURTAIN_ID:
            raise ValueError("Curtain Agent 只能控制 curtain-1")
        try:
            updated = set_schedule_enabled_entry(
                schedule_id=schedule_id,
                time_str=time,
                enabled=enabled,
                repo=self.repo,
                source="Curtain Agent",
                authorization_ref=f"household:{self.root_id}",
            )
        except KeyError as err:
            raise ValueError(str(err).strip("'\"")) from err
        times = "、".join(item["time"] for item in updated)
        state_label = "啟用" if updated[0]["enabled"] else "停用"
        return {
            "device_id": CURTAIN_ID,
            "updated": updated,
            "schedules": list_schedules_data(self.repo),
            "message": f"已{state_label}客廳窗簾排程（{times}）。",
        }

    def call(self, name: str, arguments: dict) -> dict[str, object]:
        if not isinstance(arguments, dict):
            raise ValueError("工具參數須為物件")
        if name not in self.ALLOWED_TOOLS:
            raise ValueError("Curtain Agent 工具不允許控制其他設備")
        method = getattr(self, name)
        inspect.signature(method).bind(**arguments)
        return method(**arguments)


CURTAIN_SYSTEM = """你是 Curtain Agent，專門負責控制客廳智慧窗簾 curtain-1。使用繁體中文，每回合只回傳一個 JSON 物件。
系統已將目前窗簾狀態、fresh 旗標、邏輯時間與排程清單放在使用者訊息的 tool_result 欄位，不需重複呼叫 get_curtain_context。
若要調整窗簾位置或停止移動且 fresh=false，請以 {"ask":"目前沒有收到新鮮的窗簾狀態，請確認設備與 MQTT／Matter 連線"} 告知使用者；排程管理（新增／刪除／啟停）不受設備連線狀態限制。
位置定義：0% 代表全關（遮擋陽光／保護隱私），50% 代表半開，100% 代表全開（完全拉開讓陽光照進來）。
可根據使用者情境需求推理目標位置與排程操作：
- 例如「打開窗簾」、「全開」、「讓陽光進來」、「房間太暗了想透光」：呼叫 set_curtain_position 設定 position=100（若說「開一點點／微開」可設 30；「開一半／半開」設 50）。
- 例如「關窗簾」、「拉上窗簾」、「外面太陽太刺眼」、「想睡覺／看電影要遮光」：呼叫 set_curtain_position 設定 position=0。
- 例如「把窗簾再開大一點」：依目前 position 往上增加 25～30（最高 100）；「關小一點」則減少 25～30（最低 0）。
- 例如「停止窗簾」：呼叫 stop_curtain_movement。
- 例如「設定早上 7 點打開窗簾」：呼叫 schedule_curtain 設定 time="07:00", position=100。
- 例如「刪除早上 7 點的窗簾排程」或「刪除全部排程」：呼叫 delete_curtain_schedule（依 schedule_id、time 或 delete_all=true）。
- 例如「停用 07:00 的窗簾排程」或「啟用 07:00 的窗簾排程」：呼叫 set_curtain_schedule_enabled（依 schedule_id 或 time，並設定 enabled=false 或 true）。

工具呼叫格式：
1. 調整位置：{"tool":"set_curtain_position","arguments":{"device_id":"curtain-1","position":100,"duration_seconds":2.0},"summary":"簡短摘要"}
2. 停止移動：{"tool":"stop_curtain_movement","arguments":{"device_id":"curtain-1"},"summary":"停止窗簾"}
3. 新增排程：{"tool":"schedule_curtain","arguments":{"device_id":"curtain-1","time":"07:00","position":100,"enabled":true},"summary":"新增窗簾排程"}
4. 刪除排程：{"tool":"delete_curtain_schedule","arguments":{"device_id":"curtain-1","time":"07:00"},"summary":"刪除窗簾排程"}
5. 啟用／停用排程：{"tool":"set_curtain_schedule_enabled","arguments":{"device_id":"curtain-1","time":"07:00","enabled":false},"summary":"停用窗簾排程"}
若僅查詢窗簾狀態或排程清單，可直接回傳：{"finish":"<給使用者的狀態回覆，例如：客廳窗簾目前位置 50%，共有 1 筆每日排程>"}
若指令不明確（例如有多筆排程但未指定哪一筆），回傳：{"ask":"<給使用者的具體問題，例如：目前有兩筆窗簾排程，請問要刪除 07:00 還是 19:00 那一筆？>"}
提交移動指令不代表設備已完成，必須等待設備回報確認。不得控制 curtain-1 以外的任何設備，不得回傳 Markdown 或 JSON 以外的文字。"""

_COMPLETING_TOOLS = {
    "set_curtain_position",
    "stop_curtain_movement",
    "schedule_curtain",
    "delete_curtain_schedule",
    "set_curtain_schedule_enabled",
}


async def curtain_session(repo, event, budget, parent_id, root_id, progress=None):
    """Run Curtain Agent using the configured LLM provider with deterministic fallback when no model is configured."""
    from smart_home_energy.agents.runtime import (
        ProviderConfigurationError,
        ProviderUnavailable,
        validate_agent_reply_text,
    )
    from smart_home_energy.agents.mcp.server import MCPToolExecutionError, SmartHomeMCPServer
    from smart_home_energy.storage.repository import AgentRun

    started = budget.monotonic()
    before = budget.count
    run_id = uuid4().hex
    original_text = event.payload.get("text", "")
    tools = CurtainTools(repo, root_id, original_text)
    mcp = SmartHomeMCPServer(repo)
    status = "failed"
    message = "窗簾指令未完成"
    provider_name = "none"

    if progress:
        progress("Curtain Agent 正在分析窗簾控制需求")

    def _run_deterministic(provider_label: str, summary_label: str, context: dict[str, Any]) -> tuple[str, str]:
        parsed = parse_curtain_command(original_text)
        kind = parsed["kind"]
        if kind == "curtain_position":
            if not context.get("fresh"):
                return "needs_details", "目前沒有收到新鮮的窗簾狀態，尚未送出指令；請確認窗簾與 MQTT／Matter 連線。"
            res = mcp.call_tool_value(
                "Curtain Agent",
                "set_curtain_position",
                {"device_id": CURTAIN_ID, "position": parsed["position"], "duration_seconds": parsed.get("duration_seconds", 2.0)},
                tool_instance=tools,
                run_id=run_id,
                provider=provider_label,
                device_id=CURTAIN_ID,
                summary=summary_label,
            )
            return "completed", str(res["message"])
        if kind == "curtain_stop":
            if not context.get("fresh"):
                return "needs_details", "目前沒有收到新鮮的窗簾狀態，尚未送出停止指令；請確認窗簾與 MQTT／Matter 連線。"
            res = mcp.call_tool_value(
                "Curtain Agent",
                "stop_curtain_movement",
                {"device_id": CURTAIN_ID},
                tool_instance=tools,
                run_id=run_id,
                provider=provider_label,
                device_id=CURTAIN_ID,
                summary=summary_label,
            )
            return "completed", str(res["message"])
        if kind == "curtain_schedule_create":
            res = mcp.call_tool_value(
                "Curtain Agent",
                "schedule_curtain",
                {"device_id": CURTAIN_ID, "time": parsed["time"], "position": parsed["position"], "enabled": parsed.get("enabled", True)},
                tool_instance=tools,
                run_id=run_id,
                provider=provider_label,
                device_id=CURTAIN_ID,
                summary=summary_label,
            )
            return "completed", str(res["message"])
        if kind == "curtain_schedule_toggle":
            res = mcp.call_tool_value(
                "Curtain Agent",
                "set_curtain_schedule_enabled",
                {"device_id": CURTAIN_ID, "time": parsed.get("time"), "enabled": parsed.get("enabled", False)},
                tool_instance=tools,
                run_id=run_id,
                provider=provider_label,
                device_id=CURTAIN_ID,
                summary=summary_label,
            )
            return "completed", str(res["message"])
        if kind == "curtain_schedule_delete":
            args: dict[str, Any] = {"device_id": CURTAIN_ID}
            if parsed.get("delete_all"):
                args["delete_all"] = True
            if parsed.get("time"):
                args["time"] = parsed["time"]
            res = mcp.call_tool_value(
                "Curtain Agent",
                "delete_curtain_schedule",
                args,
                tool_instance=tools,
                run_id=run_id,
                provider=provider_label,
                device_id=CURTAIN_ID,
                summary=summary_label,
            )
            return "completed", str(res["message"])
        raise ValueError(f"未知的窗簾指令類型：{kind}")

    context: dict[str, Any] = {}
    try:
        context = mcp.call_tool_value("Curtain Agent", "get_curtain_context", {}, tool_instance=tools)
        if not budget.providers:
            provider_name = "deterministic-curtain-agent"
            status, message = _run_deterministic(provider_name, "無模型環境確定性窗簾控制", context)
        else:
            messages = [
                {"role": "system", "content": CURTAIN_SYSTEM},
                {"role": "user", "content": json.dumps({"text": original_text, "tool_result": context}, ensure_ascii=False)},
            ]
            while True:
                reply = await budget.complete(messages, repo, run_id)
                provider_name = budget.providers[budget.index].name if budget.providers else "none"
                try:
                    if len(reply) > 65536:
                        raise ValueError("模型回覆過大")
                    action = json.loads(reply)
                    if not isinstance(action, dict):
                        raise ValueError("回覆須為 JSON 物件")
                    if set(action) in ({"ask"}, {"finish"}):
                        text_out = validate_agent_reply_text(action.get("ask", action.get("finish")))
                        status = "needs_details" if "ask" in action else "completed"
                        message = text_out
                        break
                    if set(action) != {"tool", "arguments", "summary"} or not isinstance(action["summary"], str):
                        raise ValueError("工具動作格式不符")
                    result = mcp.call_tool_value(
                        "Curtain Agent",
                        action["tool"],
                        action["arguments"],
                        tool_instance=tools,
                        run_id=run_id,
                        provider=provider_name,
                        device_id=CURTAIN_ID,
                        summary=action["summary"],
                    )
                    messages.extend(
                        [
                            {"role": "assistant", "content": reply},
                            {"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)},
                        ]
                    )
                    if action["tool"] in _COMPLETING_TOOLS:
                        status = "completed"
                        message = str(result["message"])
                        break
                except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
                    if not isinstance(error, MCPToolExecutionError):
                        repo.log_tool(run_id, {"protocol": "MCP", "role": "Curtain Agent", "device_id": CURTAIN_ID, "error": str(error)})
                    messages.append({"role": "user", "content": json.dumps({"error": str(error)}, ensure_ascii=False)})
    except (ProviderUnavailable, ProviderConfigurationError) as error:
        try:
            provider_name = "deterministic-curtain-fallback"
            status, message = _run_deterministic(provider_name, "模型不可用時改採確定性窗簾控制", context)
        except ValueError:
            message = str(error)
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        message = str(error)
        status = "needs_details"

    run = AgentRun(
        run_id,
        event.event_id,
        status,
        provider_name,
        budget.count - before,
        budget.monotonic() - started,
        message,
        parent_id,
        CURTAIN_ID,
        "Curtain Agent",
    )
    repo.record_run(run)
    return encode(run)
