import { useRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import { Html } from "@react-three/drei";
import { Mesh, MeshBasicMaterial } from "three";
import type { SpeakerState } from "../hooks/useVoiceBridge";

const STATUS_META: Record<SpeakerState, { color: string; label: string }> = {
  idle: { color: "#64748b", label: "智慧音箱・待命" },
  listening: { color: "#38bdf8", label: "收音中…" },
  processing: { color: "#f59e0b", label: "傳達給系統中…" },
  replying: { color: "#34d399", label: "系統回覆中" },
  error: { color: "#f87171", label: "收音／傳送異常" },
};

export default function SmartSpeaker({
  state,
  replyText,
  reduced,
  onClick,
}: {
  state: SpeakerState;
  replyText: string;
  reduced: boolean;
  onClick: () => void;
}) {
  // Html 若在畫布綁定事件目標前掛載，目標改變時會重建並觸發 removeChild 錯誤
  const canvasReady = useThree((s) => Boolean(s.events.connected));
  const pointerDownPos = useRef<[number, number] | null>(null);
  const ringRef = useRef<Mesh>(null);
  const pulseRef = useRef<Mesh>(null);
  const meta = STATUS_META[state];

  useFrame(({ clock }) => {
    const t = clock.elapsedTime;
    if (ringRef.current) {
      const mat = ringRef.current.material as MeshBasicMaterial;
      if (state === "listening" && !reduced) {
        mat.opacity = 0.55 + Math.sin(t * 7) * 0.45;
      } else if (state === "processing" && !reduced) {
        ringRef.current.rotation.z = t * 4;
        mat.opacity = 0.95;
      } else if (state === "replying" && !reduced) {
        mat.opacity = 0.65 + Math.sin(t * 10) * 0.35;
      } else {
        mat.opacity = state === "idle" ? 0.35 : 0.9;
      }
    }

    if (pulseRef.current) {
      const active = (state === "listening" || state === "replying") && !reduced;
      pulseRef.current.visible = active;
      if (active) {
        const p = (t * 1.4) % 1;
        const s = 1 + p * 2.2;
        pulseRef.current.scale.set(s, s, 1);
        (pulseRef.current.material as MeshBasicMaterial).opacity = (1 - p) * 0.65;
      }
    }
  });

  return (
    <group
      position={[0.15, 0.59, -2.35]}
      onPointerDown={(e) => { pointerDownPos.current = [e.clientX, e.clientY]; }}
      onClick={(e) => {
        const down = pointerDownPos.current;
        pointerDownPos.current = null;
        if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) >= 5) return;
        e.stopPropagation();
        onClick();
      }}
      onPointerOver={() => {
        document.body.style.cursor = "pointer";
      }}
      onPointerOut={() => {
        document.body.style.cursor = "auto";
      }}
    >
      {/* 音箱底座 */}
      <mesh position={[0, 0.015, 0]} castShadow receiveShadow>
        <cylinderGeometry args={[0.11, 0.115, 0.03, 24]} />
        <meshStandardMaterial color="#1f2624" roughness={0.6} />
      </mesh>
      {/* 音箱織布主體 */}
      <mesh position={[0, 0.145, 0]} castShadow receiveShadow>
        <cylinderGeometry args={[0.105, 0.11, 0.23, 24]} />
        <meshStandardMaterial color="#343e39" roughness={0.9} />
      </mesh>
      {/* 頂部消光蓋板 */}
      <mesh position={[0, 0.262, 0]} castShadow>
        <cylinderGeometry args={[0.102, 0.105, 0.01, 24]} />
        <meshStandardMaterial color="#252c29" roughness={0.45} />
      </mesh>
      {/* 頂部狀態 LED 燈環 */}
      <mesh ref={ringRef} position={[0, 0.269, 0]} rotation={[-Math.PI / 2, 0, 0]}>
        <ringGeometry args={[0.068, 0.09, 28]} />
        <meshBasicMaterial color={meta.color} transparent opacity={0.85} />
      </mesh>
      {/* 收音／回覆擴散光環 */}
      <mesh ref={pulseRef} position={[0, 0.27, 0]} rotation={[-Math.PI / 2, 0, 0]} visible={false}>
        <ringGeometry args={[0.095, 0.115, 28]} />
        <meshBasicMaterial color={meta.color} transparent opacity={0.5} />
      </mesh>

      {/* 狀態提示標籤（非待命時顯示） */}
      {canvasReady && state !== "idle" && (
        <Html position={[0, 0.44, 0]} center zIndexRange={[10, 0]} style={{ pointerEvents: "none" }}>
          <div
            style={{
              background: "rgba(24, 31, 28, 0.9)",
              color: "#f8fafc",
              padding: "3px 8px",
              borderRadius: "999px",
              fontSize: "11px", lineHeight: 1.3, fontFamily: "system-ui, -apple-system, 'Noto Sans TC', sans-serif",
              whiteSpace: "nowrap",
              maxWidth: "180px",
              overflow: "hidden",
              textOverflow: "ellipsis",
              border: `1px solid ${meta.color}`,
            }}
          >
            {state === "replying" && replyText ? `🔊 ${replyText}` : `🎙️ ${meta.label}`}
          </div>
        </Html>
      )}
    </group>
  );
}