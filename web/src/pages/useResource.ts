import { useEffect, useState } from "react";
import { json } from "../services/api";

export function useResource<T>(path: string) {
  const [value, setValue] = useState<T | null>(null), [error, setError] = useState("");
  useEffect(() => { let active = true; const load = () => json<T>(path).then(v => { if (active) { setValue(v); setError(""); } }).catch(() => { if (active) setError("無法讀取本機資料，請確認服務已啟動。"); }); void load(); const timer = window.setInterval(load, 5000); return () => { active = false; clearInterval(timer); }; }, [path]);
  return { value, error };
}
