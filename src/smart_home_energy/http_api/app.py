"""Local HTTP facade. Durable requests are executed only by the resident controller."""

from datetime import datetime
import json
import os
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from smart_home_energy.core.defaults import preferences
from smart_home_energy.core.config import HemsSettings
from smart_home_energy.core.domain import encode, utcnow
from smart_home_energy.core.paths import PROJECT_ROOT
from smart_home_energy.agents.mcp.server import SmartHomeMCPServer, create_mcp_router
from smart_home_energy.storage.repository import Repository
from smart_home_energy.http_api.schemas import ACRequest, BulbRequest, WasherRequest, WebRequest


def create_app(repo: Repository | None = None, hems: HemsSettings | None = None,
               static_directory: Path | None = None) -> FastAPI:
    hems = hems or HemsSettings.from_env()
    repo = repo or Repository(hems.database)
    mcp_server = SmartHomeMCPServer(repo, hems)
    runtime_url = os.getenv("HEMS_COPILOT_RUNTIME_URL", "http://127.0.0.1:8503").rstrip("/")
    app = FastAPI(title="智慧客廳本機 API", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)

    @app.get("/api/home")
    def home():
        from smart_home_energy.devices.curtain import service as curtain
        from smart_home_energy.control.lighting_runner import lighting_summary
        with repo.transaction():
            clock, real = repo.clock(), utcnow()
            devices = {}
            for identifier in ("ac-1", "washer-1", "bulb-1", "curtain-1", "tv-1"):
                state = repo.device(identifier)
                fresh = False
                if state and state.get("observed_at"):
                    try:
                        age = (real - datetime.fromisoformat(state["observed_at"])).total_seconds()
                        fresh = -2 <= age <= 10
                    except (TypeError, ValueError):
                        fresh = False
                is_scheduled_device = identifier in {"ac-1", "washer-1"}
                entry = {
                    "state": state,
                    "fresh": fresh,
                    "active_task": encode(repo.active_task(identifier)) if is_scheduled_device else None,
                    "latest_task": encode(repo.latest_task(identifier)) if is_scheduled_device else None,
                }
                if identifier == "bulb-1":
                    entry["automation"] = lighting_summary(repo, real)
                elif identifier == "curtain-1":
                    entry["schedules"] = curtain.list_schedules_data(repo)
                devices[identifier] = entry
            return {"server_time": real.isoformat(), "clock": {"now": clock.now(real).isoformat(),
                    "speed": clock.speed, "clock_id": clock.clock_id}, "devices": devices,
                    "preferences": preferences(repo), "program": encode(hems.program())}

    @app.post("/api/requests", status_code=202)
    def submit(body: WebRequest):
        payload = body.payload.model_dump(mode="json", exclude_none=True)
        # Null quiet periods are meaningful; other absent fields are omitted.
        if isinstance(body, WasherRequest):
            payload["constraints"] = body.payload.constraints.model_dump(mode="json")
        with repo.transaction():
            previous = repo.request(body.request_id)
            if previous:
                if previous["kind"] != body.kind or json.loads(previous["payload"]) != payload:
                    raise HTTPException(409, "請求識別碼已用於其他內容")
            else:
                task_id = payload.get("task_id")
                if task_id:
                    try:
                        task = repo.task(task_id)
                    except ValueError as error:
                        raise HTTPException(404, str(error)) from error
                    if task.version != payload["expected_version"]:
                        raise HTTPException(409, "任務版本已改變，請刷新後重試")
                    if isinstance(body, (ACRequest, WasherRequest)) and task.device_id != payload["device_id"]:
                        raise HTTPException(409, "設備與任務不符")
                    if body.kind == "approve" and task.device_id == "washer-1" and "max_cost" not in payload:
                        raise HTTPException(422, "洗衣計畫需要核准費用上限")
                elif isinstance(body, (ACRequest, WasherRequest, BulbRequest)) and repo.active_task(payload["device_id"]):
                    raise HTTPException(409, "此設備已有未完成任務，請修改目前計畫")
                repo.submit(body.request_id, body.kind, payload)
        return {"request_id": body.request_id}

    @app.get("/api/assistant")
    def assistant_state():
        from smart_home_energy.http_api.agui import extract_cards_from_events
        stored_messages = repo.assistant_messages("home")
        messages = []
        for message in stored_messages:
            if message["role"] != "assistant" or not message["id"].startswith("assistant:"):
                messages.append(message)
                continue
            run_id = message["id"].split(":", 1)[1]
            cards = extract_cards_from_events(repo.assistant_events(run_id, 0))
            if cards:
                message["toolCalls"] = [
                    {
                        "id": card["tool_call_id"],
                        "type": "function",
                        "function": {
                            "name": card["tool_name"],
                            "arguments": card["arguments"],
                        },
                    }
                    for card in cards
                ]
            messages.append(message)
            messages.extend(
                {
                    "id": f"tool:{card['tool_call_id']}",
                    "role": "tool",
                    "toolCallId": card["tool_call_id"],
                    "content": card["tool_content"],
                }
                for card in cards
            )
        with repo.transaction() as db:
            runs = [dict(row) for row in db.execute("SELECT id,message_id,root_id,status,response,created,updated FROM assistant_runs ORDER BY created DESC LIMIT 100")]
        active = next((r for r in runs if r["status"] in {"pending", "running"}), None)
        return {"thread_id": "home", "messages": messages, "runs": runs,
                "tasks": [encode(task) for task in repo.recent_tasks()],
                "active": bool(active), "active_run_id": active["id"] if active else None}

    @app.post("/api/assistant/ag-ui")
    async def assistant_agui(body: dict):
        from smart_home_energy.http_api.agui import queue_run, event_stream
        try:
            run_id, _created = queue_run(repo, body)
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        last = body.get("lastEventId") or body.get("last_event_id") or 0
        try:
            last = max(0, int(last))
        except (TypeError, ValueError):
            last = 0
        return StreamingResponse(event_stream(repo, run_id, last), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})

    @app.get("/api/assistant/runs/{run_id}/events")
    def assistant_events(run_id: str, after: int = 0):
        from smart_home_energy.http_api.agui import event_stream
        if not repo.assistant_run(run_id):
            raise HTTPException(404, "找不到對話工作")
        return StreamingResponse(event_stream(repo, run_id, after), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})

    @app.get("/api/tasks/{task_id}")
    def task_snapshot(task_id: str):
        try:
            return encode(repo.task(task_id))
        except ValueError as error:
            raise HTTPException(404, str(error)) from error

    @app.get("/api/energy")
    def energy():
        from smart_home_energy.core.tariffs import device_usage_summary, household_estimate, selected_tariff
        with repo.transaction() as db:
            samples = [{"device_id": row[0], **json.loads(row[1])} for row in db.execute("SELECT device_id,data FROM samples ORDER BY id DESC LIMIT 900")]
        tariff = selected_tariff(repo, hems.tariff())
        devices = device_usage_summary(repo, tariff)
        total_power_w = sum(item["power_w"] for item in devices)
        # Unpriceable (e.g. no baseline kWh or calendar for this month): report null, not 0 or a 500.
        if any(item["month_cost"] is None for item in devices):
            incremental_cost = None
        else:
            try:
                incremental_cost = household_estimate(repo, hems.tariff())
            except (ValueError, KeyError):
                incremental_cost = None
        return {
            "incremental_cost": incremental_cost,
            "total_power_w": total_power_w,
            "devices": devices,
            "tasks": repo.recent_tasks(),
            "samples": list(reversed(samples)),
        }

    @app.get("/api/lighting")
    def lighting():
        from smart_home_energy.control.lighting_runner import lighting_snapshot
        with repo.transaction():
            return lighting_snapshot(repo, utcnow())

    @app.get("/api/settings")
    def settings():
        from smart_home_energy.core.tariffs import source_snapshot, PLANS
        config = repo.meta("tariff_settings", {"plan": "simulated", "baseline_kwh": {}, "revision": 0})
        source = repo.meta("tariff_source")
        if source:
            source_info = {key: source.get(key) for key in ("source_url", "sha256", "retrieved_at", "effective_from")}
        else:
            bundled = source_snapshot()
            source_info = {key: bundled.get(key) for key in ("source_url", "sha256", "retrieved_at", "effective_from")}
        return {"preferences": preferences(repo), "tariff": config, "tariff_plans": {"simulated": "模擬費率", **PLANS},
                "tariff_source": source_info, "clock": encode(repo.clock()), "active_tasks": [encode(t) for t in repo.active_tasks()]}

    @app.get("/api/diagnostics")
    def diagnostics():
        import os
        import httpx
        try:
            runtime_response = httpx.get(f"{runtime_url}/api/copilotkit/info", timeout=1.5)
            runtime_status = "online" if runtime_response.is_success else f"HTTP {runtime_response.status_code}"
        except httpx.RequestError:
            runtime_status = "offline"
        heartbeat = repo.meta("controller_heartbeat")
        controller_status = "offline"
        if heartbeat:
            try:
                age = (utcnow() - datetime.fromisoformat(heartbeat)).total_seconds()
                controller_status = "online" if -2 <= age <= 10 else "stale"
            except (TypeError, ValueError):
                controller_status = "unknown"
        from smart_home_energy.http_api.asr import is_asr_configured
        return {"services": {"api": "online", "copilot_runtime": runtime_status,
                "controller": controller_status, "mcp_server": "online (MCP SDK)",
                "asr": "configured" if is_asr_configured() else "unconfigured",
                "transport": os.getenv("HEMS_TRANSPORT", "mqtt")},
                "mcp_catalog": mcp_server.catalog(),
                "clock": encode(repo.clock()), "requests": repo.records("requests", 50), "agent_runs": repo.records("agent_runs", 50),
                "tool_logs": repo.records("tool_logs", 50), "audit": repo.records("audit", 50), "commands": repo.records("commands", 50)}

    @app.api_route("/api/copilotkit", methods=["GET", "POST", "OPTIONS"])
    @app.api_route("/api/copilotkit/{path:path}", methods=["GET", "POST", "OPTIONS"])
    async def copilot_runtime_proxy(request: Request, path: str = ""):
        """Keep the Vite SPA same-origin while proxying Copilot Runtime and SSE."""
        import httpx
        query = request.url.query
        url = f"{runtime_url}/api/copilotkit/{path}" + (f"?{query}" if query else "")
        headers = {key: value for key, value in request.headers.items() if key.lower() in {"accept", "content-type", "last-event-id", "authorization"}}
        client = httpx.AsyncClient(timeout=httpx.Timeout(connect=2, read=None, write=30, pool=2))
        try:
            upstream = await client.send(client.build_request(request.method, url, headers=headers, content=await request.body()), stream=True)
        except httpx.RequestError as error:
            await client.aclose()
            raise HTTPException(503, "Copilot Runtime 目前無法連線") from error
        async def body_stream():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()
        response_headers = {key: value for key, value in upstream.headers.items() if key.lower() in {"cache-control", "content-type", "x-accel-buffering", "access-control-allow-origin"}}
        return StreamingResponse(body_stream(), status_code=upstream.status_code, headers=response_headers, media_type=upstream.headers.get("content-type"))

    @app.get("/api/requests/{request_id}")
    def request_status(request_id: str):
        row = repo.request(request_id)
        if row is None:
            raise HTTPException(404, "找不到請求")
        result = {"request_id": row["id"], "kind": row["kind"], "status": row["status"], "result": row["result"]}
        payload = json.loads(row["payload"])
        if row["kind"] == "set_bulb":
            result["action"] = repo.bulb_action(request_id)
            result["target"] = {key: payload[key] for key in ("power", "brightness_percent", "kelvin") if payload.get(key) is not None}
        elif row["kind"] == "tv_control":
            result["action"] = repo.device_action(request_id)
            result["target"] = {key: payload[key] for key in ("power", "volume", "muted", "input", "playback") if payload.get(key) is not None}
        elif row["kind"] in {"curtain_position", "curtain_stop", "curtain_scene"}:
            result["action"] = repo.device_action(request_id)
            result["target"] = {key: payload[key] for key in ("position", "scene", "duration_seconds") if payload.get(key) is not None}
        return result

    @app.post("/api/asr/transcribe")
    async def asr_transcribe(request: Request):
        from urllib.parse import unquote
        from smart_home_energy.http_api.asr import AsrAuthError, AsrConfigurationError, AsrInputError, AsrRateLimitError, AsrUpstreamError, transcribe_audio
        audio_bytes = await request.body()
        content_type = request.headers.get("content-type", "audio/webm")
        raw_filename = request.headers.get("x-audio-filename", "")
        filename = unquote(raw_filename) if raw_filename else None
        try:
            text = await transcribe_audio(audio_bytes, content_type=content_type, filename=filename)
        except AsrConfigurationError as error:
            raise HTTPException(503, str(error)) from error
        except AsrInputError as error:
            raise HTTPException(error.status_code, str(error)) from error
        except AsrAuthError as error:
            raise HTTPException(401, str(error)) from error
        except AsrRateLimitError as error:
            raise HTTPException(429, str(error)) from error
        except AsrUpstreamError as error:
            raise HTTPException(502, str(error)) from error
        return {"text": text}

    from smart_home_energy.devices.curtain.service import create_curtain_router
    from smart_home_energy.devices.tv.service import create_tv_router
    app.include_router(create_curtain_router(repo))
    app.include_router(create_tv_router(repo))
    app.include_router(create_mcp_router(repo, hems, mcp_server))

    @app.get("/api/{unknown:path}", include_in_schema=False)
    def unknown_api(unknown: str):
        raise HTTPException(404, "找不到 API")

    static_directory = static_directory or PROJECT_ROOT / "web" / "dist"
    if (static_directory / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_directory, html=True), name="living-room")
    else:
        @app.get("/", include_in_schema=False)
        def missing_build():
            return JSONResponse({"detail": "請先執行 npm.cmd run build --prefix web，或使用 Vite 開發入口。"}, status_code=503)
    return app


def main():
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description="智慧客廳本機入口")
    parser.add_argument("--host", type=str, default=os.getenv("HEMS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8502")))
    args = parser.parse_args()
    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
