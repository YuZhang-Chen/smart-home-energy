import { useRef } from "react";
import { useFrame, useThree } from "@react-three/fiber";
import { Html, RoundedBox } from "@react-three/drei";
import { Group, MathUtils, Mesh, Vector3 } from "three";

export type ResidentMode = "sit" | "roam";

const SCALE = 1.32;
const SOFA_SEAT = new Vector3(-1.25, 0, 1.55);
const SEAT_Y = 0.20; // 0.76 (沙發墊頂) - 0.42 * 1.32 (腿底)
const SPEAKER_POS = new Vector3(0.15, 0.72, -2.35);

// 9 個經過邊界驗證的安全站立點（避開沙發、茶几、電視櫃、洗衣機、風扇、植栽）
const NODES: Vector3[] = [
  new Vector3(-1.25, 0, 0.82), // 0: 沙發前（進出沙發唯一通道）
  new Vector3(0.15, 0, 0.82),  // 1: 沙發右前
  new Vector3(1.10, 0, 0.82),  // 2: 客廳右中
  new Vector3(1.85, 0, 0.15),  // 3: 右側靠風扇區
  new Vector3(1.05, 0, -1.05), // 4: 茶几右側走道
  new Vector3(1.55, 0, -1.55), // 5: 掃地機／洗衣機前
  new Vector3(0.25, 0, -1.55), // 6: 智慧音箱前
  new Vector3(-1.95, 0, -1.15),// 7: 電視櫃左前
  new Vector3(-2.35, 0, 0.35), // 8: 窗簾旁左側走道
];

// 只連接確定不會穿過任何家具的相鄰節點
const EDGES: Record<number, number[]> = {
  0: [1, 8],
  1: [0, 2],
  2: [1, 3, 4],
  3: [2, 4],
  4: [2, 3, 5, 6],
  5: [4, 6],
  6: [4, 5, 7],
  7: [6, 8],
  8: [7, 0],
};

function findPath(from: number, to: number): number[] {
  if (from === to) return [to];
  const queue: number[][] = [[from]];
  const seen = new Set<number>([from]);
  while (queue.length > 0) {
    const path = queue.shift()!;
    const last = path[path.length - 1];
    for (const next of EDGES[last] || []) {
      if (seen.has(next)) continue;
      const nextPath = [...path, next];
      if (next === to) return nextPath.slice(1); // 不含起點
      seen.add(next);
      queue.push(nextPath);
    }
  }
  return [to];
}

function randomOtherNode(current: number): number {
  const candidates = NODES.map((_, i) => i).filter((i) => i !== current);
  return candidates[Math.floor(Math.random() * candidates.length)];
}

export default function ResidentAvatar({
  mode,
  isSpeaking,
  speechText,
  reduced,
  onToggleMode,
}: {
  mode: ResidentMode;
  isSpeaking: boolean;
  speechText: string;
  reduced: boolean;
  onToggleMode: () => void;
}) {
  // Html 若在畫布綁定事件目標前掛載，目標改變時會重建並觸發 removeChild 錯誤
  const canvasReady = useThree((s) => Boolean(s.events.connected));
  const pointerDownPos = useRef<[number, number] | null>(null);
  const root = useRef<Group>(null);
  const body = useRef<Group>(null);
  const leftLeg = useRef<Group>(null);
  const rightLeg = useRef<Group>(null);
  const leftArm = useRef<Group>(null);
  const rightArm = useRef<Group>(null);
  const mouth = useRef<Mesh>(null);
  const waveRefs = useRef<(Mesh | null)[]>([]);

  const pos = useRef(SOFA_SEAT.clone());
  const currentNode = useRef(0);
  const pathQueue = useRef<number[]>([]);
  const phase = useRef<"seated" | "stepping_out" | "walking" | "idle" | "stepping_in">(
    mode === "sit" ? "seated" : "stepping_out",
  );
  const pauseTimer = useRef(0);
  const pauseDuration = useRef(1.8);
  const walkSpeed = useRef(1.0);
  const idleYaw = useRef(Math.PI);
  const walkPhase = useRef(0);
  const prevMode = useRef<ResidentMode>(mode);

  useFrame((state, delta) => {
    const dt = Math.min(delta, 0.05);
    const g = root.current;
    if (!g) return;

    // 偵測模式切換，立即規劃安全路徑
    if (mode !== prevMode.current) {
      prevMode.current = mode;
      if (mode === "sit") {
        if (phase.current !== "seated") {
          pathQueue.current = findPath(currentNode.current, 0);
          phase.current = "walking";
        }
      } else {
        if (phase.current === "seated" || phase.current === "stepping_in") {
          phase.current = "stepping_out";
        } else {
          const dest = randomOtherNode(currentNode.current);
          pathQueue.current = findPath(currentNode.current, dest);
          walkSpeed.current = 0.85 + Math.random() * 0.4;
          phase.current = "walking";
        }
      }
    }

    let moving = false;
    let isSeated = false;
    let targetYaw = idleYaw.current;

    const moveToward = (target: Vector3, speed: number): boolean => {
      const dir = target.clone().sub(pos.current);
      dir.y = 0;
      const dist = dir.length();
      if (dist <= 0.05) {
        pos.current.x = target.x;
        pos.current.z = target.z;
        return true;
      }
      dir.normalize();
      pos.current.addScaledVector(dir, Math.min(dist, dt * speed));
      targetYaw = Math.atan2(dir.x, dir.z);
      moving = true;
      return false;
    };

    if (mode === "sit") {
      if (phase.current === "seated") {
        pos.current.copy(SOFA_SEAT);
        isSeated = true;
        targetYaw = Math.PI;
      } else if (phase.current === "stepping_in") {
        if (moveToward(SOFA_SEAT, 1.15)) {
          phase.current = "seated";
          isSeated = true;
          targetYaw = Math.PI;
        }
      } else {
        if (pathQueue.current.length === 0) {
          if (currentNode.current === 0) {
            phase.current = "stepping_in";
          } else {
            pathQueue.current = findPath(currentNode.current, 0);
          }
        } else {
          const next = pathQueue.current[0];
          if (moveToward(NODES[next], 1.25)) {
            currentNode.current = next;
            pathQueue.current.shift();
            if (next === 0 && pathQueue.current.length === 0) {
              phase.current = "stepping_in";
            }
          }
        }
      }
    } else {
      // roam 隨機散步模式
      if (phase.current === "stepping_out") {
        if (moveToward(NODES[0], 1.1)) {
          currentNode.current = 0;
          const dest = randomOtherNode(0);
          pathQueue.current = findPath(0, dest);
          walkSpeed.current = 0.85 + Math.random() * 0.4;
          phase.current = "walking";
        }
      } else if (phase.current === "walking") {
        if (pathQueue.current.length === 0) {
          phase.current = "idle";
          pauseTimer.current = 0;
          pauseDuration.current = 1.0 + Math.random() * 2.5;
          // 停下來時隨機面向某處（或音箱）
          if (Math.random() < 0.45) {
            const toSpeaker = SPEAKER_POS.clone().sub(pos.current);
            idleYaw.current = Math.atan2(toSpeaker.x, toSpeaker.z);
          } else {
            idleYaw.current = Math.random() * Math.PI * 2 - Math.PI;
          }
        } else {
          const next = pathQueue.current[0];
          const speed = isSpeaking ? 0.45 : walkSpeed.current;
          if (moveToward(NODES[next], speed)) {
            currentNode.current = next;
            pathQueue.current.shift();
          }
        }
      } else {
        // idle 停留張望
        pauseTimer.current += dt;
        targetYaw = idleYaw.current;
        if (pauseTimer.current >= pauseDuration.current) {
          const dest = randomOtherNode(currentNode.current);
          pathQueue.current = findPath(currentNode.current, dest);
          walkSpeed.current = 0.85 + Math.random() * 0.4;
          phase.current = "walking";
        }
      }
    }

    if (isSpeaking && !moving) {
      const toSpeaker = SPEAKER_POS.clone().sub(pos.current);
      targetYaw = Math.atan2(toSpeaker.x, toSpeaker.z);
    }

    g.position.x = pos.current.x;
    g.position.z = pos.current.z;
    g.position.y = MathUtils.lerp(g.position.y, isSeated ? SEAT_Y : 0, dt * 10);

    let diff = targetYaw - g.rotation.y;
    while (diff > Math.PI) diff -= Math.PI * 2;
    while (diff < -Math.PI) diff += Math.PI * 2;
    g.rotation.y += diff * Math.min(1, dt * 8);

    if (moving && !reduced) {
      walkPhase.current += dt * (6.5 + walkSpeed.current * 1.5);
    } else {
      walkPhase.current = MathUtils.lerp(walkPhase.current, 0, dt * 6);
    }
    const swing = moving && !reduced ? Math.sin(walkPhase.current) * 0.55 : 0;
    const sitAngle = -Math.PI / 2.02;

    if (leftLeg.current) {
      leftLeg.current.rotation.x = MathUtils.lerp(
        leftLeg.current.rotation.x,
        isSeated ? sitAngle : swing,
        dt * 12,
      );
    }
    if (rightLeg.current) {
      rightLeg.current.rotation.x = MathUtils.lerp(
        rightLeg.current.rotation.x,
        isSeated ? sitAngle : -swing,
        dt * 12,
      );
    }
    if (leftArm.current) {
      leftArm.current.rotation.x = MathUtils.lerp(
        leftArm.current.rotation.x,
        isSeated ? -0.35 : -swing * 0.7,
        dt * 10,
      );
    }
    if (rightArm.current) {
      rightArm.current.rotation.x = MathUtils.lerp(
        rightArm.current.rotation.x,
        isSeated ? -0.35 : swing * 0.7,
        dt * 10,
      );
    }

    if (body.current && !reduced) {
      body.current.position.y = Math.sin(state.clock.elapsedTime * 2.5) * 0.008;
    }

    if (mouth.current) {
      const openScale =
        isSpeaking && !reduced
          ? 0.5 + Math.abs(Math.sin(state.clock.elapsedTime * 16)) * 1.4
          : 0.35;
      mouth.current.scale.y = MathUtils.lerp(mouth.current.scale.y, openScale, dt * 18);
    }

    const origin = new Vector3(g.position.x, g.position.y + 1.45, g.position.z);
    waveRefs.current.forEach((mesh, idx) => {
      if (!mesh) return;
      mesh.visible = isSpeaking && !reduced;
      if (!mesh.visible) return;
      const t = (state.clock.elapsedTime * 0.9 + idx * 0.33) % 1;
      mesh.position.lerpVectors(origin, SPEAKER_POS, t);
      mesh.lookAt(SPEAKER_POS);
      const s = 0.25 + t * 0.65;
      mesh.scale.set(s, s, 1);
    });
  });

  return (
    <>
      <group
        ref={root}
        position={[SOFA_SEAT.x, SEAT_Y, SOFA_SEAT.z]}
        rotation={[0, Math.PI, 0]}
        scale={SCALE}
        onPointerDown={(e) => { pointerDownPos.current = [e.clientX, e.clientY]; }}
      onClick={(e) => {
        const down = pointerDownPos.current;
        pointerDownPos.current = null;
        if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) >= 5) return;
          e.stopPropagation();
          onToggleMode();
        }}
        onPointerOver={() => {
          document.body.style.cursor = "pointer";
        }}
        onPointerOut={() => {
          document.body.style.cursor = "auto";
        }}
      >
        <group ref={body}>
          {/* 頭部 */}
          <mesh position={[0, 1.18, 0]} castShadow>
            <sphereGeometry args={[0.18, 18, 18]} />
            <meshStandardMaterial color="#f2cfb6" roughness={0.75} />
          </mesh>
          {/* 頭髮 */}
          <mesh position={[0, 1.24, -0.02]} castShadow>
            <sphereGeometry args={[0.186, 16, 12, 0, Math.PI * 2, 0, Math.PI * 0.58]} />
            <meshStandardMaterial color="#3c312b" roughness={0.85} />
          </mesh>
          {/* 眼睛 */}
          <mesh position={[-0.058, 1.19, 0.155]}>
            <sphereGeometry args={[0.022, 8, 8]} />
            <meshBasicMaterial color="#222" />
          </mesh>
          <mesh position={[0.058, 1.19, 0.155]}>
            <sphereGeometry args={[0.022, 8, 8]} />
            <meshBasicMaterial color="#222" />
          </mesh>
          {/* 嘴巴 */}
          <mesh ref={mouth} position={[0, 1.105, 0.165]}>
            <boxGeometry args={[0.065, 0.025, 0.015]} />
            <meshBasicMaterial color={isSpeaking ? "#d95d5d" : "#8b5a4a"} />
          </mesh>

          {/* 軀幹 */}
          <RoundedBox position={[0, 0.74, 0]} args={[0.36, 0.5, 0.22]} radius={0.07} castShadow>
            <meshStandardMaterial color="#5c8374" roughness={0.8} />
          </RoundedBox>

          {/* 手臂 */}
          <group ref={leftArm} position={[-0.24, 0.92, 0]}>
            <RoundedBox position={[0, -0.18, 0]} args={[0.1, 0.39, 0.1]} radius={0.04} castShadow>
              <meshStandardMaterial color="#6d9886" roughness={0.8} />
            </RoundedBox>
          </group>
          <group ref={rightArm} position={[0.24, 0.92, 0]}>
            <RoundedBox position={[0, -0.18, 0]} args={[0.1, 0.39, 0.1]} radius={0.04} castShadow>
              <meshStandardMaterial color="#6d9886" roughness={0.8} />
            </RoundedBox>
          </group>

          {/* 雙腿 */}
          <group ref={leftLeg} position={[-0.095, 0.48, 0]}>
            <RoundedBox position={[0, -0.22, 0]} args={[0.12, 0.46, 0.12]} radius={0.04} castShadow>
              <meshStandardMaterial color="#3c4856" roughness={0.85} />
            </RoundedBox>
          </group>
          <group ref={rightLeg} position={[0.095, 0.48, 0]}>
            <RoundedBox position={[0, -0.22, 0]} args={[0.12, 0.46, 0.12]} radius={0.04} castShadow>
              <meshStandardMaterial color="#3c4856" roughness={0.85} />
            </RoundedBox>
          </group>

          {/* 對話氣泡（固定小尺寸） */}
          {canvasReady && isSpeaking && speechText && (
            <Html position={[0, 1.56, 0]} center zIndexRange={[10, 0]} style={{ pointerEvents: "none" }}>
              <div
                style={{
                  background: "rgba(252, 250, 245, 0.95)",
                  color: "#2f3a34",
                  padding: "4px 10px",
                  borderRadius: "999px",
                  fontSize: "12px",
                  lineHeight: 1.35,
                  fontWeight: 500,
                  fontFamily: "system-ui, -apple-system, 'Noto Sans TC', sans-serif",
                  whiteSpace: "nowrap",
                  maxWidth: "200px",
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  boxShadow: "0 3px 10px rgba(47, 58, 52, 0.14)",
                  border: "1px solid #d7d1c3",
                }}
              >
                {speechText}
              </div>
            </Html>
          )}
        </group>
      </group>

      {[0, 1, 2].map((i) => (
        <mesh
          key={i}
          ref={(el) => {
            waveRefs.current[i] = el;
          }}
          visible={false}
        >
          <ringGeometry args={[0.09, 0.12, 24]} />
          <meshBasicMaterial color="#38bdf8" transparent opacity={0.75} side={2} />
        </mesh>
      ))}
    </>
  );
}
