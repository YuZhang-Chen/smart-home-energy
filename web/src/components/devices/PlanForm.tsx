import { useState, type FormEvent } from "react";
import { ArrowRight, CalendarClock, Waves } from "lucide-react";
import {
  localInput,
  toISO,
  type Home,
  type SceneDevice,
  type Task,
} from "../../types";

export type Submit = (kind: string, payload: Record<string, unknown>) => void;
const addMinutes = (iso: string, minutes: number) =>
  new Date(Date.parse(iso) + minutes * 60_000).toISOString();
const timeInput = (minutes: number) =>
  `${Math.floor(minutes / 60)
    .toString()
    .padStart(2, "0")}:${(minutes % 60).toString().padStart(2, "0")}`;
const minutes = (value: string) =>
  Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
const finite = (value: number | undefined, digits = 0) =>
  value === undefined ? "—" : value.toFixed(digits);

export function PlanForm({
  device,
  home,
  task,
  submit,
  busy,
}: {
  device: SceneDevice;
  home: Home;
  task: Task | null;
  submit: Submit;
  busy: boolean;
}) {
  const ac = device.id === "ac-1",
    prefs = home.preferences;
  const c = task?.ac_constraints,
    w = task?.constraints;
  const [start, setStart] = useState(
    localInput(
      ac
        ? (c?.start ?? addMinutes(home.clock.now, 10))
        : (w?.earliest ?? addMinutes(home.clock.now, 5)),
    ),
  );
  const [end, setEnd] = useState(
    localInput(
      ac
        ? (c?.end ?? addMinutes(home.clock.now, 10 + prefs.duration_minutes))
        : (w?.deadline ?? addMinutes(home.clock.now, prefs.washer_hours * 60)),
    ),
  );
  const [target, setTarget] = useState(c?.target_c ?? prefs.target_c);
  const [minimum, setMinimum] = useState(c?.minimum_c ?? prefs.minimum_c);
  const [maximum, setMaximum] = useState(c?.maximum_c ?? prefs.maximum_c);
  const [quiet, setQuiet] = useState(w ? w.quiet_start !== null : true);
  const [quietStart, setQuietStart] = useState(
    timeInput(w?.quiet_start ?? prefs.quiet_start),
  );
  const [quietEnd, setQuietEnd] = useState(
    timeInput(w?.quiet_end ?? prefs.quiet_end),
  );
  const [error, setError] = useState("");
  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    setError("");
    if (Date.parse(toISO(end)) <= Date.parse(toISO(start))) {
      setError("結束時間必須晚於開始時間。");
      return;
    }
    if (
      ac &&
      !(
        16 <= minimum &&
        minimum <= target &&
        target <= maximum &&
        maximum <= 30 &&
        minimum < maximum
      )
    ) {
      setError("目標溫度須在舒適範圍內，且上下限不能相同。");
      return;
    }
    if (!ac && quiet && quietStart === quietEnd) {
      setError("安靜時段的開始與結束不能相同。");
      return;
    }
    const context = task
      ? { task_id: task.task_id, expected_version: task.version }
      : {};
    const constraints = ac
      ? {
          start: toISO(start),
          end: toISO(end),
          target_c: target,
          minimum_c: minimum,
          maximum_c: maximum,
          ambient_c: c?.ambient_c ?? 32,
          warming_seconds: c?.warming_seconds ?? 1800,
          device_id: "ac-1",
        }
      : {
          earliest: toISO(start),
          deadline: toISO(end),
          quiet_start: quiet ? minutes(quietStart) : null,
          quiet_end: quiet ? minutes(quietEnd) : null,
          device_id: "washer-1",
        };
    submit(
      ac
        ? task
          ? "schedule_ac_form"
          : "create_ac_form"
        : task
          ? "schedule_form"
          : "create_form",
      { device_id: device.id, constraints, ...context },
    );
  };
  return (
    <form className="plan-form" onSubmit={handleSubmit}>
      <div className="section-title">
        <CalendarClock size={17} />
        <h3>{task ? "修改計畫" : "安排新的計畫"}</h3>
      </div>
      <p className="form-hint">
        {ac
          ? "設定舒適時段，確認計畫後才會開啟。"
          : "我們會在允許時段內安排完整洗衣行程。"}
      </p>
      <fieldset disabled={busy}>
        <label>
          {ac ? "開始時間" : "最早開始"}
          <input
            type="datetime-local"
            required
            aria-label={ac ? "開始時間" : "最早開始"}
            value={start}
            onChange={(e) => setStart(e.target.value)}
          />
        </label>
        <label>
          {ac ? "結束時間" : "最晚完成"}
          <input
            type="datetime-local"
            required
            aria-label={ac ? "結束時間" : "最晚完成"}
            value={end}
            onChange={(e) => setEnd(e.target.value)}
          />
        </label>
        {ac ? (
          <>
            <label>
              目標溫度 <span className="field-unit">°C</span>
              <input
                type="number"
                min="16"
                max="30"
                step="0.5"
                required
                value={target}
                onChange={(e) => setTarget(e.target.valueAsNumber)}
              />
            </label>
            <div className="field-pair">
              <label>
                舒適下限 °C
                <input
                  type="number"
                  min="16"
                  max="30"
                  step="0.5"
                  required
                  value={minimum}
                  onChange={(e) => setMinimum(e.target.valueAsNumber)}
                />
              </label>
              <label>
                舒適上限 °C
                <input
                  type="number"
                  min="16"
                  max="30"
                  step="0.5"
                  required
                  value={maximum}
                  onChange={(e) => setMaximum(e.target.valueAsNumber)}
                />
              </label>
            </div>
          </>
        ) : (
          <>
            <div className="program-info">
              <Waves size={18} />
              <span>
                標準洗衣{" "}
                <b>
                  {home.program.stages.reduce(
                    (sum, stage) => sum + stage.seconds,
                    0,
                  ) / 60}{" "}
                  分鐘
                </b>
              </span>
            </div>
            <label className="check-label">
              <input
                type="checkbox"
                checked={quiet}
                onChange={(e) => setQuiet(e.target.checked)}
              />
              避開安靜時段
            </label>
            {quiet && (
              <div className="field-pair">
                <label>
                  安靜時段開始
                  <input
                    type="time"
                    required
                    value={quietStart}
                    onChange={(e) => setQuietStart(e.target.value)}
                  />
                </label>
                <label>
                  安靜時段結束
                  <input
                    type="time"
                    required
                    value={quietEnd}
                    onChange={(e) => setQuietEnd(e.target.value)}
                  />
                </label>
              </div>
            )}
          </>
        )}
        {error && (
          <p role="alert" className="inline-error">
            {error}
          </p>
        )}
        <button className="button primary wide" type="submit">
          {busy ? "請求處理中…" : "計算並提出計畫"}
          <ArrowRight size={16} />
        </button>
      </fieldset>
      <p className="timezone-note">
        Asia/Taipei ·{" "}
        {home.clock.speed === 1 ? "真實時間" : `${home.clock.speed} 倍展示時間`}
      </p>
    </form>
  );
}
