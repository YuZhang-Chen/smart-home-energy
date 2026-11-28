import { useEffect, useState } from "react";
import { devices, labels, type Home, type Task } from "../../types";
import { PlanForm } from "../devices/PlanForm";

export function ProposalCard({ taskId, version, home, submit, busy }: { taskId?: string; version?: number; home: Home | null; submit: (kind: string, payload: Record<string, unknown>) => void; busy: boolean }) {
  const [task, setTask] = useState<Task | null>(null);
  const [reviewedVersion, setReviewedVersion] = useState(version);
  const [editing, setEditing] = useState(false);
  const [details, setDetails] = useState("");
  const [maxCost, setMaxCost] = useState<number | null>(null);
  useEffect(() => { if (!taskId) return; let live = true; const read = () => fetch(`/api/tasks/${encodeURIComponent(taskId)}`).then(r => r.ok ? r.json() : null).then(v => { if (live) setTask(v); }).catch(() => {}); void read(); const timer = window.setInterval(read, 2500); return () => { live = false; clearInterval(timer); }; }, [taskId]);
  if (!taskId || !task) return <div className="proposal-card">正在讀取已保存的設備計畫…</div>;
  const current = task.version === reviewedVersion, plan = task.ac_plan ?? task.plan, approvable = current && task.status === "pending" && plan;
  const payload = { task_id: task.task_id, expected_version: task.version };
  const editable = current && ["needs_details", "pending", "scheduled"].includes(task.status);
  const abortable = current && ["starting", "running", "stopping", "unknown"].includes(task.status);
  const resolvable = current && ["failed", "unknown"].includes(task.status);
  const formatDate = (value: string) => new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(value));
  const time = (value: number | null) => value === null ? "無" : `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
  const device = devices.find(item => item.id === task.device_id);
  return <article className="proposal-card">
    <b>{task.device_id === "ac-1" ? "冷氣計畫" : "洗衣計畫"}</b>
    <span>{labels[task.status] ?? task.status} · 版本 {task.version}</span>
    {!current && <><span>計畫已更新，請檢視最新版本。</span><button onClick={() => { setReviewedVersion(task.version); setEditing(false); setMaxCost(null); }}>載入最新版本</button></>}
    {plan && <><small>{formatDate(task.ac_plan?.constraints.start ?? task.plan!.start)} – {formatDate(task.ac_plan?.constraints.end ?? task.plan!.end)}（台北）</small>
      {task.ac_plan && <small>目標 {task.ac_plan.constraints.target_c}°C，舒適範圍 {task.ac_plan.constraints.minimum_c}–{task.ac_plan.constraints.maximum_c}°C</small>}
      {task.constraints && <small>最早 {formatDate(task.constraints.earliest)}；期限 {formatDate(task.constraints.deadline)}；安靜時段 {time(task.constraints.quiet_start)}–{time(task.constraints.quiet_end)}；行程 {task.plan?.program.name}</small>}
      <small>{plan.tariff.official ? "台電費率增量估算" : "模擬費率估算"} · {plan.energy_kwh.toFixed(3)} kWh · NT$ {plan.cost.toFixed(2)}</small></>}
    {approvable && <>{task.device_id === "washer-1" && <label>核准費用上限（NT$）<input type="number" min={plan.cost} step="any" value={maxCost ?? plan.cost} onChange={event => setMaxCost(event.target.valueAsNumber)} /></label>}
      <button disabled={busy || (task.device_id === "washer-1" && maxCost !== null && (!Number.isFinite(maxCost) || maxCost < plan.cost))} onClick={() => submit("approve", { ...payload, ...(task.device_id === "washer-1" ? { max_cost: maxCost ?? plan.cost } : {}) })}>確認計畫</button></>}
    {editable && <div className="proposal-actions"><button disabled={busy} onClick={() => setEditing(!editing)}>修改計畫</button><button className="secondary-action" disabled={busy} onClick={() => submit("cancel", payload)}>取消計畫</button></div>}
    {editing && editable && home && device && <><PlanForm key={`${task.task_id}:${task.version}`} device={device} home={home} task={task} submit={submit} busy={busy} /><label>自然語言補充<textarea value={details} onChange={event => setDetails(event.target.value)} /></label><button disabled={busy || !details.trim()} onClick={() => { submit("details", { ...payload, text: details.trim() }); setDetails(""); }}>送出補充需求</button></>}
    {abortable && <button className="secondary-action" disabled={busy} onClick={() => { if (window.confirm("送出中止請求？設備回報確認前，任務仍會顯示處理中。")) submit("abort", { ...payload, confirmed: true }); }}>中止設備任務</button>}
    {resolvable && <button className="secondary-action" disabled={busy} onClick={() => { if (window.confirm("已確認設備安全並要解除異常？")) submit("reset", { ...payload, confirmed: true }); }}>確認狀態並解除異常</button>}
  </article>;
}
