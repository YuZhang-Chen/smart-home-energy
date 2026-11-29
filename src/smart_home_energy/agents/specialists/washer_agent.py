"""Event-driven Washer Agent with JSON actions and a constrained tool boundary."""
from __future__ import annotations

import asyncio
import json
import time
from uuid import uuid4

from smart_home_energy.core.config import HemsSettings
from smart_home_energy.core.domain import encode
from smart_home_energy.storage.repository import Repository, AgentRun
from smart_home_energy.agents.runtime import (
    ProviderUnavailable, ProviderConfigurationError, configured_providers,
)
from smart_home_energy.agents.tools.washer_tools import AgentTools, TOOL_CONTRACTS

SYSTEM = """你是智慧家庭 Main Agent。使用繁體中文與使用者溝通。每回合只回傳一個 JSON 物件。
工具動作格式：{"tool":"工具名稱","arguments":{},"summary":"簡短決策摘要"}
完成格式：{"finish":"給使用者的結果"}。需補問時：{"ask":"具體問題"}。
不用展示私有推理全文。工具結果是事實依據，不能宣稱命令受理就是完成。
每次先查 get_home_state。資訊不足先補問，不自行推測日期、期限或安靜時段。
日期輸入與顯示使用 Asia/Taipei，工具日期用含時區 ISO 格式；分鐘用當地午夜後分鐘數。
TaskConstraints={earliest:ISO,deadline:ISO,quiet_start:0..1439|null,quiet_end:0..1439|null,device_id:"washer-1"}。
請依序查狀態／電價，find_schedule，validate_plan，再 propose_plan；有 approval 的未啟動任務使用 reschedule_task。
Plan 必須使用 find_schedule 傳回的完整物件，不得自行計算或修改費用與行程。
expected_version 必須來自任務狀態。補充需求以事件 text 為準，結合目前任務條件。
不能自行核准、啟動、中止或解除故障，不能操作其他任務。運轉中只查核並回報。
改排應先使用原核准的 constraints 與 max_cost 搜尋；無法滿足時說明衝突，若提出新範圍須重新核准。
沒有可行方案時不可默默放寬限制。模擬電價／預估費用必須清楚標示。
工具與參數：""" + json.dumps(TOOL_CONTRACTS, ensure_ascii=False)


async def run_agent(repo: Repository, event, hems: HemsSettings, providers=None, monotonic=time.monotonic) -> AgentRun:
    started = monotonic()
    run_id = uuid4().hex
    count, provider_name, index = 0, "none", 0
    status, message = "failed", "模型不可用，請使用表單排程"
    tools = AgentTools(repo, event.task_id)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": json.dumps(encode({"event": event, "task": tools.get_task_state()}), ensure_ascii=False)}]
    try:
        providers = configured_providers() if providers is None else providers
        if not providers:
            raise ProviderUnavailable("vLLM／Azure OpenAI 尚未設定，請使用表單排程")
        while count < hems.agent_requests:
            remaining = hems.agent_seconds - (monotonic() - started)
            if remaining <= 0:
                raise ProviderUnavailable("Agent 已達總時間上限")
            provider = providers[index]
            provider_name = provider.name
            count += 1
            timeout = min(hems.request_seconds, remaining)
            try:
                reply = await asyncio.wait_for(provider.complete(messages, timeout), timeout=timeout)
            except (ProviderUnavailable, TimeoutError) as error:
                safe_reason = str(error) if isinstance(error, ProviderUnavailable) else "模型單次請求逾時"
                repo.log_tool(run_id, {"provider": provider_name, "attempt": count, "error": safe_reason})
                if index + 1 < len(providers):
                    index += 1
                    continue
                raise ProviderUnavailable(safe_reason) from None
            if monotonic() - started >= hems.agent_seconds:
                raise ProviderUnavailable("Agent 已達總時間上限，未執行回覆中的工具")
            try:
                if len(reply) > 65536:
                    raise ValueError("模型回覆過大")
                action = json.loads(reply)
                if not isinstance(action, dict):
                    raise ValueError("動作需為 JSON 物件")
                if set(action) in ({"finish"}, {"ask"}):
                    message = action.get("finish", action.get("ask"))
                    if not isinstance(message, str) or not message.strip():
                        raise ValueError("完成／補問內容不可空白")
                    status = "needs_details" if "ask" in action else "completed"
                    repo.log_tool(run_id, {"provider": provider_name, "action": action})
                    break
                if set(action) != {"tool", "arguments", "summary"} or not isinstance(action["summary"], str) or not isinstance(action["tool"], str):
                    raise ValueError("請使用工具名稱、參數與簡短摘要的 JSON 動作")
                result = tools.call(action["tool"], action["arguments"])
                repo.log_tool(run_id, {"provider": provider_name, "action": action, "result": result})
                messages.append({"role": "assistant", "content": reply})
                messages.append({"role": "user", "content": json.dumps({"tool_result": result}, ensure_ascii=False)})
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError) as error:
                result = {"error": str(error)}
                repo.log_tool(run_id, {"provider": provider_name, "result": result})
                messages.append({"role": "user", "content": json.dumps(result, ensure_ascii=False)})
        else:
            message = "Agent 已達模型請求次數上限，請使用表單排程"
    except (ProviderUnavailable, ProviderConfigurationError) as error:
        message = str(error)
    finally:
        run = AgentRun(run_id, event.event_id, status, provider_name, count, monotonic() - started, message)
        repo.record_run(run)
        repo.finish_event(event.event_id)
    return run


def agent_worker(repo: Repository, hems: HemsSettings, stopped):
    from hashlib import sha256
    from smart_home_energy.http_api.agui import expand_for_storage

    while not stopped.is_set():
        event = repo.claim_event()
        if event:
            from smart_home_energy.agents.orchestrator import run_household
            root_id = event.payload.get("root_id")
            assistant_run = repo.assistant_run_by_root(root_id) if root_id else None
            if assistant_run:
                repo.update_assistant_run(assistant_run["id"], "running")
                repo.append_assistant_event(assistant_run["id"], {"kind": "progress", "text": "Agent 已開始分析需求"})
            try:
                run = asyncio.run(
                    run_household(
                        repo,
                        event,
                        hems,
                        progress=(
                            (lambda text: repo.append_assistant_event(assistant_run["id"], {"kind": "progress", "text": text}))
                            if assistant_run
                            else None
                        ),
                        finish_event=(assistant_run is None),
                    )
                )
            except Exception:
                # A worker failure is durable and visible; commit atomically so it never strands a run.
                if assistant_run:
                    safe_message = "家庭助理執行時發生錯誤，請查看診斷紀錄或改用設備表單。"
                    tail = [
                        {"kind": "finished"},
                        {"kind": "content", "text": safe_message},
                        {"kind": "message_end"},
                        {"kind": "error", "text": safe_message},
                    ]
                    repo.complete_assistant_run(assistant_run["id"], event.event_id, "failed", safe_message, tail)
                else:
                    repo.finish_event(event.event_id)
                continue

            if assistant_run:
                status = run.status if run.status in {"completed", "needs_details", "partial_success"} else "failed"
                tail_events: list[dict] = [{"kind": "finished"}]
                if status != "failed":
                    existing = repo.assistant_events(assistant_run["id"], 0)
                    sent_tool_ids = {
                        row["payload"].get("tool_call_id")
                        for row in existing
                        if isinstance(row.get("payload"), dict) and row["payload"].get("tool_call_id")
                    }
                    light_request = sha256(f"{root_id}:bulb-1".encode()).hexdigest()
                    if repo.request(light_request) and f"light:{light_request}" not in sent_tool_ids:
                        tail_events.extend(
                            expand_for_storage(
                                {
                                    "kind": "light_card",
                                    "tool_call_id": f"light:{light_request}",
                                    "request_id": light_request,
                                }
                            )
                        )
                    with repo.transaction() as db:
                        delegated = db.execute(
                            "SELECT device_id,task_id FROM delegations WHERE root_id=? AND task_id IS NOT NULL ORDER BY rowid",
                            (root_id,),
                        ).fetchall()
                    for item in delegated:
                        try:
                            task = repo.task(item["task_id"])
                        except ValueError:
                            continue
                        tool_id = f"plan:{task.task_id}:{task.version}"
                        if tool_id in sent_tool_ids or not (task.plan or task.ac_plan):
                            continue
                        sent_tool_ids.add(tool_id)
                        tail_events.extend(
                            expand_for_storage(
                                {
                                    "kind": "task_card",
                                    "tool_call_id": tool_id,
                                    "task_id": task.task_id,
                                    "version": task.version,
                                    "device_id": task.device_id,
                                }
                            )
                        )
                    tv_request = sha256(f"{root_id}:tv-1".encode()).hexdigest()
                    curtain_request = sha256(f"{root_id}:curtain-1".encode()).hexdigest()
                    has_tv_req = repo.request(tv_request) is not None
                    has_curtain_req = repo.request(curtain_request) is not None
                    with repo.transaction() as db:
                        run_rows = db.execute("SELECT data FROM agent_runs ORDER BY rowid DESC LIMIT 20").fetchall()
                    for row in run_rows:
                        info = json.loads(row["data"])
                        if info.get("event_id") != event.event_id or info.get("status") != "completed":
                            continue
                        dev = info.get("device_id")
                        if dev == "tv-1" and f"tv:{root_id}" not in sent_tool_ids:
                            sent_tool_ids.add(f"tv:{root_id}")
                            card: dict = {
                                "kind": "tv_card",
                                "tool_call_id": f"tv:{root_id}",
                                "device_id": "tv-1",
                                "summary": str(info.get("message") or "客廳電視已更新"),
                            }
                            if has_tv_req:
                                card["request_id"] = tv_request
                            tail_events.extend(expand_for_storage(card))
                        elif dev == "curtain-1" and f"curtain:{root_id}" not in sent_tool_ids:
                            sent_tool_ids.add(f"curtain:{root_id}")
                            card = {
                                "kind": "curtain_card",
                                "tool_call_id": f"curtain:{root_id}",
                                "device_id": "curtain-1",
                                "summary": str(info.get("message") or "客廳窗簾已更新"),
                            }
                            if has_curtain_req:
                                card["request_id"] = curtain_request
                            tail_events.extend(expand_for_storage(card))
                tail_events.append({"kind": "content", "text": run.message})
                tail_events.append({"kind": "message_end"})
                tail_events.append({"kind": "error" if status == "failed" else "done", "text": run.message})
                repo.complete_assistant_run(assistant_run["id"], event.event_id, status, run.message, tail_events)
        else:
            stopped.wait(.5)
