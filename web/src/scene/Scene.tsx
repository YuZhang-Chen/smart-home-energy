import {
  Component,
  Suspense,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
import {
  Canvas,
  useFrame,
  useThree,
  type ThreeEvent,
} from "@react-three/fiber";
import { OrbitControls, RoundedBox } from "@react-three/drei";
import {
  Color,
  AmbientLight,
  DirectionalLight,
  Group,
  HemisphereLight,
  MathUtils,
  MeshStandardMaterial,
  Object3D,
  PointLight,
  Vector3,
  PCFShadowMap,
} from "three";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import { devices, isAnimating, type DeviceId, type Home } from "../types";
import { calculateDayNight, displayedMinute, type DayNightState } from "../utils/dayNight";
import CurtainPanels from "./CurtainPanels";
import OutdoorScene from "./OutdoorScene";
import TVScreen from "./TVScreen";
import ResidentAvatar, { type ResidentMode } from "./ResidentAvatar";
import SmartSpeaker from "./SmartSpeaker";
import type { SpeakerState } from "../hooks/useVoiceBridge";

type Vec = [number, number, number];
const wood = "#bb9065",
  cream = "#eee8d9",
  green = "#637a5a",
  dark = "#343e39";
function Block({
  at,
  size,
  color,
  rotation,
  ...props
}: {
  at: Vec;
  size: Vec;
  color: string;
  rotation?: Vec;
  castShadow?: boolean;
  receiveShadow?: boolean;
}) {
  return (
    <mesh position={at} rotation={rotation} castShadow receiveShadow {...props}>
      <boxGeometry args={size} />
      <meshStandardMaterial color={color} roughness={0.85} />
    </mesh>
  );
}
function Soft({
  at,
  size,
  color,
  radius = 0.06,
}: {
  at: Vec;
  size: Vec;
  color: string;
  radius?: number;
}) {
  return (
    <RoundedBox
      position={at}
      args={size}
      radius={radius}
      smoothness={2}
      castShadow
      receiveShadow
    >
      <meshStandardMaterial color={color} roughness={0.95} />
    </RoundedBox>
  );
}
function Cylinder({
  at,
  args,
  color,
  rotation,
}: {
  at: Vec;
  args: [number, number, number, number?];
  color: string;
  rotation?: Vec;
}) {
  return (
    <mesh position={at} rotation={rotation} castShadow receiveShadow>
      <cylinderGeometry args={args} />
      <meshStandardMaterial color={color} roughness={0.7} />
    </mesh>
  );
}
function Plant({ at, scale = 1 }: { at: Vec; scale?: number }) {
  return (
    <group position={at} scale={scale}>
      <Cylinder at={[0, 0.2, 0]} args={[0.23, 0.17, 0.4, 8]} color="#dfcfb4" />
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <group key={i} rotation={[0, i * 1.05, 0]}>
          <Cylinder
            at={[0.06, 0.6, 0]}
            args={[0.012, 0.018, 0.7, 5]}
            color={green}
            rotation={[0, 0, -0.2]}
          />
          <mesh
            position={[0.2, 0.75 + (i % 2) * 0.18, 0]}
            rotation={[0.2, 0, -0.75]}
            scale={[0.15, 0.35, 0.07]}
            castShadow
          >
            <icosahedronGeometry args={[1, 0]} />
            <meshStandardMaterial color={i % 2 ? "#82956b" : green} />
          </mesh>
        </group>
      ))}
    </group>
  );
}

function Pickable({
  id,
  at,
  selected,
  onSelect,
  onHover,
  children,
}: {
  id: DeviceId;
  at: Vec;
  selected: DeviceId;
  onSelect: (id: DeviceId) => void;
  onHover: (id: DeviceId | null) => void;
  children: ReactNode;
}) {
  const [hovered, setHovered] = useState(false);
  const down = useRef<[number, number] | null>(null);
  const controls = useThree((s) => s.controls) as OrbitControlsImpl | null;
  const dragging = useRef(false);
  useEffect(() => {
    const start = () => {
      dragging.current = true;
    };
    const end = () => {
      dragging.current = false;
    };
    controls?.addEventListener("start", start);
    controls?.addEventListener("end", end);
    return () => {
      controls?.removeEventListener("start", start);
      controls?.removeEventListener("end", end);
    };
  }, [controls]);
  useEffect(() => {
    if (hovered) document.body.style.cursor = "pointer";
    return () => {
      document.body.style.cursor = "";
    };
  }, [hovered]);
  const stop = (e: ThreeEvent<PointerEvent>) => {
    e.stopPropagation();
    setHovered(false);
    onHover(null);
  };
  return (
    <group
      position={at}
      onPointerOver={(e) => {
        e.stopPropagation();
        if (!dragging.current) {
          setHovered(true);
          onHover(id);
        }
      }}
      onPointerOut={stop}
      onPointerDown={(e) => {
        down.current = [e.clientX, e.clientY];
      }}
      onClick={(e) => {
        e.stopPropagation();
        if (
          down.current &&
          Math.hypot(e.clientX - down.current[0], e.clientY - down.current[1]) <
            5
        )
          onSelect(id);
        down.current = null;
      }}
    >
      {children}
      {selected === id && (
        <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.015 - at[1], 0]}>
          <ringGeometry args={[0.62, 0.66, 48]} />
          <meshBasicMaterial
            color="#a0b78b"
            transparent
            opacity={0.8}
            depthWrite={false}
          />
        </mesh>
      )}
    </group>
  );
}

const labelPositions: Record<DeviceId, Vec> = {
  "ac-1": [-0.65, 3.01, -2.77],
  "washer-1": [2.85, 1.55, -1.95],
  "tv-1": [-0.7, 2.4, -2.69],
  "curtain-1": [-3.9, 3.1, -0.35],
  "bulb-1": [-0.55, 3.3, 0.1],
  "fan-1": [3.05, 1.95, 1.55],
  "fan-2": [-3.15, 1.95, -0.55],
  "robot-vacuum-1": [1.5, 0.42, -2.15],
};
function LabelTracker({
  id,
  element,
}: {
  id: DeviceId;
  element: RefObject<HTMLDivElement | null>;
}) {
  const point = useRef(new Vector3());
  useFrame(({ camera, size }) => {
    if (!element.current) return;
    point.current.set(...labelPositions[id]).project(camera);
    element.current.style.transform = `translate(-50%, -100%) translate(${((point.current.x + 1) * size.width) / 2}px, ${((1 - point.current.y) * size.height) / 2}px)`;
    element.current.style.visibility =
      Math.abs(point.current.z) <= 1 ? "visible" : "hidden";
  });
  return null;
}

function Walls() {
  const back = useRef<Group>(null),
    left = useRef<Group>(null);
  useFrame(({ camera }) => {
    if (back.current) back.current.visible = camera.position.z > -2.95;
    if (left.current) left.current.visible = camera.position.x > -3.95;
  });
  return (
    <>
      <group ref={back}>
        <Block at={[0, 1.55, -3.1]} size={[8.2, 3.1, 0.18]} color="#e8e3d5" />
        <Block at={[0, 0.1, -2.98]} size={[8, 0.16, 0.05]} color="#d1c4ad" />
        <Block at={[0, 3.1, -3.1]} size={[8.25, 0.06, 0.24]} color="#f7f1e7" />
      </group>
      <group ref={left}>
        <Block at={[-4.1, 1.55, -2.65]} size={[0.18, 3.1, 0.9]} color="#eeeadf" />
        <Block at={[-4.1, 1.55, 2.3]} size={[0.18, 3.1, 1.6]} color="#eeeadf" />
        <Block at={[-4.1, 0.1, -0.35]} size={[0.18, 0.2, 3.7]} color="#eeeadf" />
        <Block at={[-4.1, 2.975, -0.35]} size={[0.18, 0.25, 3.7]} color="#eeeadf" />
        <Block at={[-4.1, 0.21, -0.35]} size={[0.22, 0.05, 3.76]} color="#dfd7c6" />
        <Block at={[-4.1, 2.84, -0.35]} size={[0.22, 0.05, 3.76]} color="#dfd7c6" />
        <Block at={[-4.1, 1.525, -2.2]} size={[0.22, 2.66, 0.06]} color="#dfd7c6" />
        <Block at={[-4.1, 1.525, 1.5]} size={[0.22, 2.66, 0.06]} color="#dfd7c6" />
        <Block at={[-3.98, 0.1, 0]} size={[0.05, 0.16, 6]} color="#d1c4ad" />
        <Block at={[-4.1, 3.1, 0]} size={[0.24, 0.06, 6.25]} color="#f7f1e7" />
      </group>
    </>
  );
}

function Furniture() {
  return (
    <>
      <Soft
        at={[0, -0.22, 0]}
        size={[8.6, 0.4, 6.6]}
        color="#d1bea0"
        radius={0.12}
      />
      <Block at={[0, -0.005, 0]} size={[8, 0.05, 6]} color="#d5b68d" />
      {Array.from({ length: 15 }, (_, i) => (
        <Block
          key={i}
          at={[-3.73 + i * 0.53, 0.023, 0]}
          size={[0.012, 0.003, 6]}
          color="#bda17e"
        />
      ))}
      {[0, 1, 2, 3, 4].map((i) => (
        <Block
          key={i}
          at={[i % 2 ? 0 : -1.8, 0.025, -2.4 + i * 1.2]}
          size={[i % 2 ? 8 : 4.4, 0.003, 0.012]}
          color="#c1a580"
        />
      ))}
      <Walls />
      <Soft
        at={[-0.7, 0.055, 0.45]}
        size={[4.25, 0.045, 3.35]}
        color="#c3c8af"
        radius={0.02}
      />
      <Block at={[-0.7, 0.081, 0.45]} size={[3.9, 0.005, 3]} color="#cbd0ba" />
      {[-1.5, 0.1].map((x) =>
        [-2.15, -2.7].map((z) => (
          <Block
            key={`${x}${z}`}
            at={[x, 0.17, z]}
            size={[0.08, 0.3, 0.08]}
            color={dark}
          />
        )),
      )}
      <Soft
        at={[-0.7, 0.38, -2.45]}
        size={[3.6, 0.42, 0.7]}
        color={wood}
        radius={0.025}
      />
      {[-1.8, -0.7, 0.4].map((x) => (
        <Block
          key={x}
          at={[x, 0.37, -2.089]}
          size={[1.05, 0.29, 0.02]}
          color="#b68b61"
        />
      ))}
      <Cylinder
        at={[-2.1, 0.68, -2.45]}
        args={[0.13, 0.12, 0.18, 10]}
        color="#dfd5bd"
      />
      <Plant at={[0.6, 0.59, -2.45]} scale={0.4} />
      <group position={[-0.8, 0, 1.65]}>
        {[-1.3, 1.3].map((x) =>
          [-0.3, 0.3].map((z) => (
            <Cylinder
              key={`${x}${z}`}
              at={[x, 0.16, z]}
              args={[0.045, 0.035, 0.25, 6]}
              color={wood}
            />
          )),
        )}
        <Soft at={[0, 0.39, 0]} size={[3.05, 0.4, 1.1]} color="#c4bda9" />
        <Soft at={[0, 0.88, 0.42]} size={[3.05, 0.9, 0.27]} color={cream} />
        {[-1.47, 1.47].map((x) => (
          <Soft
            key={x}
            at={[x, 0.66, 0]}
            size={[0.3, 0.65, 1.16]}
            color={cream}
          />
        ))}
        {[-0.69, 0.69].map((x) => (
          <Soft
            key={x}
            at={[x, 0.65, -0.1]}
            size={[1.3, 0.22, 0.85]}
            color="#e6decd"
          />
        ))}
        <group rotation={[0, 0.15, 0.12]}>
          <Soft
            at={[-0.93, 1.01, 0.22]}
            size={[0.5, 0.48, 0.17]}
            color={green}
          />
        </group>
        <group rotation={[0, -0.1, -0.15]}>
          <Soft
            at={[1.0, 0.93, 0.2]}
            size={[0.45, 0.43, 0.18]}
            color="#c49a70"
          />
        </group>
        <Block
          at={[0.75, 0.77, -0.17]}
          size={[0.55, 0.025, 0.67]}
          color="#aab399"
        />
      </group>
      <group position={[-0.65, 0, -0.03]}>
        {[-0.6, 0.6].map((x) =>
          [-0.3, 0.3].map((z) => (
            <Block
              key={`${x}${z}`}
              at={[x, 0.25, z]}
              size={[0.07, 0.5, 0.07]}
              color={wood}
              rotation={[0, 0, x > 0 ? -0.12 : 0.12]}
            />
          )),
        )}
        <Soft
          at={[0, 0.51, 0]}
          size={[1.75, 0.12, 0.95]}
          color="#c6a276"
          radius={0.05}
        />
        <Block
          at={[-0.33, 0.6, -0.12]}
          size={[0.4, 0.05, 0.32]}
          color="#ece5cf"
          rotation={[0, 0.12, 0]}
        />
        <Block
          at={[-0.3, 0.63, -0.1]}
          size={[0.35, 0.025, 0.27]}
          color={green}
          rotation={[0, -0.08, 0]}
        />
        <Cylinder
          at={[0.4, 0.66, 0.05]}
          args={[0.085, 0.07, 0.18, 12]}
          color="#f3edde"
        />
        <Cylinder
          at={[0.4, 0.755, 0.05]}
          args={[0.062, 0.062, 0.006, 12]}
          color="#695546"
        />
      </group>
      <Plant at={[-3.15, 0, 2]} scale={1.3} />
      <Cylinder
        at={[-2.9, 0.28, -2.2]}
        args={[0.28, 0.24, 0.55, 8]}
        color="#e7d6b9"
      />
      <Plant at={[-2.9, 0.55, -2.2]} scale={0.7} />
      <group position={[2.85, 0, -1.9]}>
        <Block at={[0, 0.04, 0]} size={[1.9, 0.04, 1.8]} color="#d9d5ca" />
        <Block at={[0, 1.4, -0.94]} size={[1.9, 2.8, 0.05]} color="#d9dace" />
        <Block at={[0, 1.75, -0.55]} size={[1.7, 0.08, 0.6]} color={wood} />
        <Block
          at={[-0.48, 1.91, -0.55]}
          size={[0.5, 0.23, 0.38]}
          color="#f2ead9"
        />
        <Block
          at={[-0.48, 2.04, -0.55]}
          size={[0.48, 0.04, 0.36]}
          color="#c4bba2"
        />
        <Plant at={[0.45, 1.8, -0.55]} scale={0.4} />
      </group>
    </>
  );
}

function Fan({
  power = false,
  speed = 1,
  oscillate = false,
  reduced = false,
}: {
  power?: boolean;
  speed?: number;
  oscillate?: boolean;
  reduced?: boolean;
}) {
  const head = useRef<Group>(null);
  const blades = useRef<Group>(null);

  useFrame(({ clock }, delta) => {
    if (reduced) return;
    if (blades.current && power) {
      const angularSpeed = 4 + Math.max(1, Math.min(5, speed)) * 4.5;
      blades.current.rotation.z -= delta * angularSpeed;
    }
    if (head.current) {
      const targetYaw =
        power && oscillate ? Math.sin(clock.elapsedTime * 1.1) * 0.65 : 0;
      head.current.rotation.y = MathUtils.lerp(
        head.current.rotation.y,
        targetYaw,
        1 - Math.exp(-delta * 6),
      );
    }
  });

  return (
    <group>
      <Cylinder
        at={[0, 0.08, 0]}
        args={[0.36, 0.4, 0.12, 16]}
        color="#dce0d2"
      />
      <Cylinder
        at={[0, 0.63, 0]}
        args={[0.045, 0.055, 1.1, 8]}
        color="#a4ad9c"
      />
      <group ref={head} position={[0, 1.3, 0]}>
        <Cylinder
          at={[0, 0, 0]}
          args={[0.43, 0.43, 0.13, 24]}
          rotation={[Math.PI / 2, 0, 0]}
          color="#d7ddd0"
        />
        <group ref={blades} position={[0, 0, 0.09]}>
          {[0, 1, 2].map((i) => (
            <group key={i} rotation={[0, 0, (i * Math.PI * 2) / 3]}>
              <mesh position={[0.17, 0, 0]} scale={[0.24, 0.09, 0.025]}>
                <sphereGeometry args={[1, 8, 6]} />
                <meshStandardMaterial color={power ? "#6f8a63" : "#8b9d82"} />
              </mesh>
            </group>
          ))}
        </group>
        {[0.2, 0.32, 0.43].map((r) => (
          <mesh key={r} position={[0, 0, 0.13]}>
            <torusGeometry args={[r, 0.012, 4, 32]} />
            <meshStandardMaterial color="#bbc3b2" />
          </mesh>
        ))}
        <Cylinder
          at={[0, 0, 0.15]}
          args={[0.07, 0.07, 0.04, 12]}
          rotation={[Math.PI / 2, 0, 0]}
          color={cream}
        />
      </group>
    </group>
  );
}

function AirConditioner({
  running,
  reduced,
}: {
  running: boolean;
  reduced: boolean;
}) {
  const stream = useRef<Group>(null);
  useFrame(({ clock }) => {
    if (stream.current && running && !reduced)
      stream.current.position.y =
        -0.25 - (Math.sin(clock.elapsedTime * 2) + 1) * 0.06;
  });
  return (
    <>
      <Soft
        at={[0, 0, 0]}
        size={[1.75, 0.43, 0.34]}
        color="#f7f5ee"
        radius={0.055}
      />
      <Block at={[0, -0.1, 0.18]} size={[1.48, 0.065, 0.025]} color="#a1aba4" />
      <Block
        at={[0, -0.13, 0.19]}
        size={[1.45, 0.025, 0.04]}
        color={running ? "#7faeac" : "#d4d9cd"}
      />
      <mesh position={[0.63, 0.035, 0.18]}>
        <circleGeometry args={[0.019, 12]} />
        <meshBasicMaterial color={running ? "#8ba771" : "#c3c7bc"} />
      </mesh>
      {running && (
        <group ref={stream} position={[0, -0.3, 0.3]}>
          {[-0.45, 0, 0.45].map((x) => (
            <mesh key={x} position={[x, 0, 0.2]} rotation={[-0.6, 0, 0]}>
              <boxGeometry args={[0.018, 0.45, 0.014]} />
              <meshBasicMaterial color="#a6d6d2" transparent opacity={0.6} />
            </mesh>
          ))}
        </group>
      )}
    </>
  );
}

function Washer({ running, reduced }: { running: boolean; reduced: boolean }) {
  const drum = useRef<Group>(null);
  useFrame((_, delta) => {
    if (drum.current && running && !reduced)
      drum.current.rotation.z += delta * 1.6;
  });
  return (
    <>
      <Soft
        at={[0, 0.65, 0]}
        size={[1.12, 1.22, 1.02]}
        color="#f1f2e9"
        radius={0.045}
      />
      <Block at={[0, 1.11, 0.525]} size={[1.02, 0.19, 0.015]} color="#e4e6dd" />
      <Block at={[-0.3, 1.11, 0.54]} size={[0.3, 0.09, 0.02]} color="#c7cec0" />
      <Cylinder
        at={[0.05, 1.11, 0.55]}
        args={[0.064, 0.064, 0.025, 16]}
        rotation={[Math.PI / 2, 0, 0]}
        color="#aeb9a7"
      />
      <Block
        at={[0.32, 1.11, 0.54]}
        size={[0.18, 0.07, 0.02]}
        color={running ? "#799b83" : "#4c5b53"}
      />
      <Cylinder
        at={[0, 0.61, 0.53]}
        args={[0.41, 0.41, 0.07, 32]}
        rotation={[Math.PI / 2, 0, 0]}
        color="#adb5aa"
      />
      <Cylinder
        at={[0, 0.61, 0.575]}
        args={[0.335, 0.335, 0.025, 32]}
        rotation={[Math.PI / 2, 0, 0]}
        color="#3c4c48"
      />
      <group position={[0, 0.61, 0.595]} ref={drum}>
        {[0, 1, 2].map((i) => (
          <group rotation={[0, 0, i * 2.1]} key={i}>
            <mesh position={[0.13, 0, 0]} scale={[0.16, 0.1, 0.02]}>
              <icosahedronGeometry args={[1, 1]} />
              <meshStandardMaterial color={i === 0 ? "#b7ccb8" : "#90a6a0"} />
            </mesh>
          </group>
        ))}
      </group>
      <mesh position={[0, 0.61, 0.62]}>
        <circleGeometry args={[0.32, 32]} />
        <meshStandardMaterial
          color="#a3c0b8"
          transparent
          opacity={0.16}
          roughness={0.15}
          depthWrite={false}
        />
      </mesh>
      <Block
        at={[0.38, 0.65, 0.61]}
        size={[0.07, 0.22, 0.07]}
        color="#f8f6ed"
      />
    </>
  );
}

function Lamp({ on, level, mired, reduced }: { on: boolean; level: number; mired: number; reduced: boolean }) {
  const light = useRef<PointLight>(null),
    material = useRef<MeshStandardMaterial>(null);
  const color = new Color("#ffcd9a").lerp(new Color("#f5f9ff"), Math.max(0, Math.min(1, (370 - mired) / 216)));
  useFrame((_, dt) => {
    const alpha = reduced ? 1 : 1 - Math.exp(-dt * 18);
    if (light.current)
      light.current.intensity = MathUtils.lerp(
        light.current.intensity,
        on ? 26 * level : 0,
        alpha,
      );
    if (material.current)
      material.current.emissiveIntensity = MathUtils.lerp(
        material.current.emissiveIntensity,
        on ? 1.4 * level : 0,
        alpha,
      );
    if (light.current) light.current.color.lerp(color, alpha);
    if (material.current) material.current.emissive.lerp(color, alpha);
  });
  return (
    <>
      <Cylinder at={[0, 0.27, 0]} args={[0.012, 0.012, 0.55, 6]} color={dark} />
      <Cylinder
        at={[0, -0.04, 0]}
        args={[0.16, 0.38, 0.25, 16]}
        color="#c2a679"
      />
      <mesh position={[0, -0.2, 0]} castShadow>
        <sphereGeometry args={[0.13, 12, 8]} />
        <meshStandardMaterial
          ref={material}
          color="#fff3cf"
          emissive={new Color("#ffd99a")}
          emissiveIntensity={on ? 1.4 * level : 0}
        />
      </mesh>
      <pointLight
        ref={light}
        position={[0, -0.35, 0]}
        intensity={on ? 26 * level : 0}
        color={color}
        distance={9}
        decay={2}
      />
    </>
  );
}


/* =========================================================
   新增：虛擬掃地機器人 3D 模型
   只新增這個元件，不修改原本其他家電與燈光邏輯。
   ========================================================= */

function RobotVacuum({
  status,
  mode,
  reduced,
}: {
  status: string;
  mode: string;
  reduced: boolean;
}) {
  const body = useRef<Group>(null);
  const leftBrush = useRef<Group>(null);
  const rightBrush = useRef<Group>(null);

  const heading = useRef(0);
  const targetHeading = useRef(0);
  const previousStatus = useRef(status);
  const initialized = useRef(false);
  const visualReturning = useRef(false);
  const returnPath = useRef<[number, number][]>([]);
  const returnPathIndex = useRef(0);
  const returnPlanTimer = useRef(0);
  const turning = useRef(false);
  const wallFollowSide = useRef<-1 | 0 | 1>(0);
  const stuckTimer = useRef(0);
  const lastPosition = useRef<[number, number]>([0, 0]);

  // 保留目前場景中的充電座位置：充電座 group 在世界座標 [1.5, 0, -2.78]。
  // RobotVacuum 的父 group 在 [1.5, 0, -2.15]，因此停靠點使用局部座標。
  const dockPoint: [number, number] = [0, -0.20];
  const running = status === "cleaning";
  const returning = status === "returning" || visualReturning.current;
  const active = running || returning;
  const modeSpeed = mode === "quiet" ? 0.68 : mode === "strong" ? 1.28 : 1;

  // 所有座標均為 RobotVacuum 父 group 的局部 X/Z 座標。
  // 邊界依實際房間地板範圍放寬，避免尚未接近牆面就被判定為碰撞。
  const bounds = { minX: -5.50, maxX: 2.50, minZ: -0.85, maxZ: 5.15 };
  const robotRadius = 0.34;
  const rectObstacles = [
    // 洗衣機
    { x: 1.35, z: 0.25, halfX: 0.56, halfZ: 0.51 },
    // 沙發
    { x: -2.30, z: 3.80, halfX: 1.53, halfZ: 0.56 },
    // 茶几
    { x: -2.15, z: 2.12, halfX: 0.88, halfZ: 0.48 },
  ];
  const circleObstacles = [
    { x: 1.55, z: 3.70, radius: 0.84 }, // 立扇
    { x: -4.65, z: 4.15, radius: 0.62 }, // 左側大型植栽
    { x: -4.40, z: -0.05, radius: 0.62 }, // 後側植栽
  ];

  // 充電座前方保留窄通道；其他位置仍完整套用牆壁與家具碰撞。
  const inDockApproach = (x: number, z: number) =>
    Math.abs(x - dockPoint[0]) < 0.25 &&
    z >= dockPoint[1] - 0.18 && z <= dockPoint[1] + 0.12;

  const isBlocked = (x: number, z: number): boolean => {
    if (inDockApproach(x, z)) return false;
    if (
      x < bounds.minX + robotRadius ||
      x > bounds.maxX - robotRadius ||
      z < bounds.minZ + robotRadius ||
      z > bounds.maxZ - robotRadius
    ) return true;

    for (const o of rectObstacles) {
      if (
        Math.abs(x - o.x) < o.halfX + robotRadius + 0.04 &&
        Math.abs(z - o.z) < o.halfZ + robotRadius + 0.04
      ) return true;
    }
    for (const o of circleObstacles) {
      if (Math.hypot(x - o.x, z - o.z) < o.radius + robotRadius + 0.04) return true;
    }
    return false;
  };

  const rayClearance = (x: number, z: number, angle: number, maxDistance: number) => {
    // 較細的取樣可減少「還有空間卻提早轉彎」的情況。
    for (let d = 0.06; d <= maxDistance; d += 0.06) {
      if (isBlocked(x + Math.sin(angle) * d, z + Math.cos(angle) * d)) return d;
    }
    return maxDistance;
  };

  const chooseCleaningHeading = (
    x: number,
    z: number,
    currentHeading: number,
  ): number | null => {
    let bestHeading: number | null = null;
    let bestScore = -Infinity;
    const offsets = [
      0, Math.PI / 12, -Math.PI / 12,
      Math.PI / 6, -Math.PI / 6,
      Math.PI / 4, -Math.PI / 4,
      Math.PI / 3, -Math.PI / 3,
      Math.PI / 2, -Math.PI / 2,
      Math.PI * 2 / 3, -Math.PI * 2 / 3,
      Math.PI * 5 / 6, -Math.PI * 5 / 6,
      Math.PI,
    ];

    for (const offset of offsets) {
      const angle = currentHeading + offset;
      const front = rayClearance(x, z, angle, 1.8);
      if (front < 0.12) continue;

      const left = rayClearance(x, z, angle - Math.PI / 2, 1.0);
      const right = rayClearance(x, z, angle + Math.PI / 2, 1.0);
      // 偏好能貼近牆面/家具邊緣的方向，但保留安全間距。
      const sideDistance = Math.min(left, right);
      const edgeBonus = sideDistance < 0.90
        ? 1.0 - Math.min(1, Math.abs(sideDistance - 0.28) / 0.72)
        : 0;
      const forwardBonus = Math.min(front, 1.8) * 0.55;
      const turnCost = Math.abs(offset) * 0.10;

      // 角落方向只加分，不會為了角落分數選擇被障礙物封死的路徑。
      const px = x + Math.sin(angle) * Math.min(front, 1.0);
      const pz = z + Math.cos(angle) * Math.min(front, 1.0);
      const nearXEdge = Math.min(px - bounds.minX, bounds.maxX - px) < 1.0;
      const nearZEdge = Math.min(pz - bounds.minZ, bounds.maxZ - pz) < 1.0;
      const cornerBonus = nearXEdge && nearZEdge ? 0.45 : 0;
      const score = forwardBonus + edgeBonus * 1.15 + cornerBonus - turnCost;

      if (score > bestScore) {
        bestScore = score;
        bestHeading = angle;
      }
    }

    if (bestHeading !== null) {
      const left = rayClearance(x, z, bestHeading - Math.PI / 2, 0.95);
      const right = rayClearance(x, z, bestHeading + Math.PI / 2, 0.95);
      wallFollowSide.current = Math.min(left, right) < 0.90
        ? (left <= right ? -1 : 1)
        : 0;
    }
    return bestHeading;
  };

  // 有界 BFS：只在房間內搜尋，起點若貼近障礙物會自動尋找最近可行格，並避免斜向穿過家具角落。
  const buildReturnPath = (startX: number, startZ: number): [number, number][] => {
    const cell = 0.18;
    const minX = bounds.minX + robotRadius;
    const minZ = bounds.minZ + robotRadius;
    const maxGX = Math.floor((bounds.maxX - robotRadius - minX) / cell);
    const maxGZ = Math.floor((bounds.maxZ - robotRadius - minZ) / cell);
    const toGrid = (x: number, z: number): [number, number] => [
      Math.max(0, Math.min(maxGX, Math.round((x - minX) / cell))),
      Math.max(0, Math.min(maxGZ, Math.round((z - minZ) / cell))),
    ];
    const toWorld = (gx: number, gz: number): [number, number] => [
      minX + gx * cell,
      minZ + gz * cell,
    ];
    let [sx, sz] = toGrid(startX, startZ);
    const [gx, gz] = toGrid(dockPoint[0], dockPoint[1]);

    // 若起點網格剛好壓到障礙物邊界，往外找最近的可行網格
    if (isBlocked(...toWorld(sx, sz))) {
      let found = false;
      for (let r = 1; r <= 4 && !found; r++) {
        for (let dx = -r; dx <= r && !found; dx++) {
          for (let dz = -r; dz <= r && !found; dz++) {
            const nx = sx + dx;
            const nz = sz + dz;
            if (nx < 0 || nz < 0 || nx > maxGX || nz > maxGZ) continue;
            if (!isBlocked(...toWorld(nx, nz))) {
              sx = nx;
              sz = nz;
              found = true;
            }
          }
        }
      }
    }

    const key = (x: number, z: number) => x + ',' + z;
    const queue: [number, number][] = [[sx, sz]];
    const cameFrom = new Map<string, string>();
    const seen = new Set<string>([key(sx, sz)]);
    const dirs: [number, number][] = [
      [1, 0], [-1, 0], [0, 1], [0, -1],
      [1, 1], [1, -1], [-1, 1], [-1, -1],
    ];

    for (let head = 0; head < queue.length && head < 12000; head++) {
      const [cx, cz] = queue[head];
      if (cx === gx && cz === gz) {
        let cursor = key(cx, cz);
        const reversed: [number, number][] = [toWorld(cx, cz)];
        while (cameFrom.has(cursor)) {
          cursor = cameFrom.get(cursor)!;
          const [px, pz] = cursor.split(',').map(Number);
          reversed.push(toWorld(px, pz));
        }
        reversed.reverse();
        if (reversed.length > 1) reversed.shift();
        reversed.push(dockPoint);
        return reversed;
      }

      for (const [dx, dz] of dirs) {
        const nx = cx + dx;
        const nz = cz + dz;
        if (nx < 0 || nz < 0 || nx > maxGX || nz > maxGZ) continue;
        const k = key(nx, nz);
        if (seen.has(k)) continue;
        const [wx, wz] = toWorld(nx, nz);
        if (isBlocked(wx, wz)) continue;
        if (dx !== 0 && dz !== 0) {
          const sideA = toWorld(cx + dx, cz);
          const sideB = toWorld(cx, cz + dz);
          if (isBlocked(...sideA) || isBlocked(...sideB)) continue;
        }
        seen.add(k);
        cameFrom.set(k, key(cx, cz));
        queue.push([nx, nz]);
      }
    }
    // 保底：若極端位置找不到 BFS 路徑，仍直接朝充電座緩慢移動，避免卡死原地
    return [dockPoint];
  };

  useFrame((_, delta) => {
    const robot = body.current;
    if (!robot) return;
    const dt = Math.min(delta, 0.05);

    if (!initialized.current) {
      initialized.current = true;
      robot.position.set(dockPoint[0], 0, dockPoint[1]);
      heading.current = 0;
      targetHeading.current = 0;
      previousStatus.current = status;
      lastPosition.current = [robot.position.x, robot.position.z];
    }

    if (status !== previousStatus.current) {
      const old = previousStatus.current;
      if (status === "cleaning") {
        if (["charging", "docked", "idle", "completed"].includes(old)) {
          robot.position.set(dockPoint[0], 0, dockPoint[1]);
          heading.current = 0;
          targetHeading.current = 0;
        }
        visualReturning.current = false;
        turning.current = false;
        wallFollowSide.current = 0;
        stuckTimer.current = 0;
      } else if (status === "returning") {
        visualReturning.current = true;
        returnPath.current = [];
        returnPathIndex.current = 0;
        returnPlanTimer.current = 0;
        turning.current = false;
      } else if (status === "paused") {
        visualReturning.current = false;
      } else if (["charging", "docked", "idle", "completed"].includes(status)) {
        visualReturning.current = false;
        robot.position.set(dockPoint[0], 0, dockPoint[1]);
        heading.current = 0;
        targetHeading.current = 0;
        returnPath.current = [];
        returnPathIndex.current = 0;
      }
      previousStatus.current = status;
    }

    const returningNow = status === "returning" || visualReturning.current;
    if (running || returningNow) {
      const x = robot.position.x;
      const z = robot.position.z;

      if (returningNow) {
        const distanceToDock = Math.hypot(x - dockPoint[0], z - dockPoint[1]);
        if (distanceToDock <= 0.11) {
          robot.position.set(dockPoint[0], 0, dockPoint[1]);
          heading.current = 0;
          targetHeading.current = 0;
          robot.rotation.y = 0;
          visualReturning.current = false;
          returnPath.current = [];
          returnPathIndex.current = 0;
          turning.current = false;
        } else {
          returnPlanTimer.current += dt;
          if (returnPath.current.length === 0 && returnPlanTimer.current >= 0.1) {
            returnPath.current = buildReturnPath(x, z);
            returnPathIndex.current = 0;
            returnPlanTimer.current = 0;
          }

          let target = returnPath.current[returnPathIndex.current];
          while (
            target &&
            returnPathIndex.current < returnPath.current.length - 1 &&
            Math.hypot(target[0] - x, target[1] - z) < 0.14
          ) {
            returnPathIndex.current++;
            target = returnPath.current[returnPathIndex.current];
          }

          if (!target) {
            target = dockPoint;
          }

          const targetAngle = Math.atan2(target[0] - x, target[1] - z);
          const diff = Math.atan2(
            Math.sin(targetAngle - heading.current),
            Math.cos(targetAngle - heading.current),
          );
          const turnStep = Math.min(Math.abs(diff), 4.5 * dt);
          heading.current += Math.sign(diff) * turnStep;
          robot.rotation.y = heading.current;

          if (Math.abs(diff) < 0.25) {
            const distance = Math.hypot(target[0] - x, target[1] - z);
            const move = Math.min(0.85 * dt, distance);
            const nx = x + Math.sin(heading.current) * move;
            const nz = z + Math.cos(heading.current) * move;
            const finalDockSegment = returnPathIndex.current >= returnPath.current.length - 1;
            const canStep =
              !isBlocked(nx, nz) ||
              isBlocked(x, z) ||
              finalDockSegment ||
              inDockApproach(nx, nz);
            if (canStep) {
              robot.position.x = nx;
              robot.position.z = nz;
            } else {
              returnPath.current = [];
              returnPathIndex.current = 0;
              returnPlanTimer.current = 0;
            }
          }
        }
      } else {
        const front = rayClearance(x, z, heading.current, 1.0);
        const leftSide = rayClearance(x, z, heading.current - Math.PI / 2, 1.0);
        const rightSide = rayClearance(x, z, heading.current + Math.PI / 2, 1.0);

        // 僅在真正接近障礙物時轉向；碰撞範圍已包含機器人半徑。
        const needsNewDirection = front <= 0.12;
        if (needsNewDirection && !turning.current) {
          const nextHeading = chooseCleaningHeading(x, z, heading.current);
          if (nextHeading !== null) {
            targetHeading.current = nextHeading;
            turning.current = true;
          } else {
            const backX = x - Math.sin(heading.current) * 0.16;
            const backZ = z - Math.cos(heading.current) * 0.16;
            if (!isBlocked(backX, backZ)) {
              robot.position.x = backX;
              robot.position.z = backZ;
            }
            targetHeading.current = heading.current + Math.PI * 0.65;
            turning.current = true;
          }
        }

        if (turning.current) {
          const diff = Math.atan2(
            Math.sin(targetHeading.current - heading.current),
            Math.cos(targetHeading.current - heading.current),
          );
          const turnStep = Math.min(Math.abs(diff), 3.0 * dt);
          heading.current += Math.sign(diff) * turnStep;
          robot.rotation.y = heading.current;
          if (Math.abs(diff) < 0.07) {
            heading.current = targetHeading.current;
            robot.rotation.y = heading.current;
            turning.current = false;
          }
        } else if (!needsNewDirection) {
          // 沿牆/家具邊緣追蹤：保持與膨脹碰撞面的距離約 0.28m。
          // side 值是相對機器人中心到安全碰撞邊界的距離。
          let sideCorrection = 0;
          if (wallFollowSide.current === -1 && leftSide < 0.98) {
            sideCorrection = -(leftSide - 0.28) * 0.55;
          } else if (wallFollowSide.current === 1 && rightSide < 0.98) {
            sideCorrection = (rightSide - 0.28) * 0.55;
          } else if (leftSide < 0.72 || rightSide < 0.72) {
            wallFollowSide.current = leftSide <= rightSide ? -1 : 1;
          } else {
            wallFollowSide.current = 0;
          }
          heading.current += Math.max(-0.55, Math.min(0.55, sideCorrection)) * dt;
          robot.rotation.y = heading.current;

          const adjustedFront = rayClearance(x, z, heading.current, 0.55);
          const obstacleSlowdown = adjustedFront < 0.55
            ? Math.max(0.68, adjustedFront / 0.55)
            : 1;
          const speed = 0.58 * modeSpeed * obstacleSlowdown;
          const nx = x + Math.sin(heading.current) * speed * dt;
          const nz = z + Math.cos(heading.current) * speed * dt;

          if (!isBlocked(nx, nz)) {
            robot.position.x = nx;
            robot.position.z = nz;
          } else {
            const nextHeading = chooseCleaningHeading(x, z, heading.current);
            if (nextHeading !== null) {
              targetHeading.current = nextHeading;
            } else {
              targetHeading.current = heading.current + Math.PI / 2;
            }
            turning.current = true;
          }
        }

        // 卡住偵測：位置長時間幾乎不變時，倒退再重新選路。
        const moved = Math.hypot(
          robot.position.x - lastPosition.current[0],
          robot.position.z - lastPosition.current[1],
        );
        if (moved < 0.002) stuckTimer.current += dt;
        else stuckTimer.current = 0;
        if (stuckTimer.current > 1.8 && !turning.current) {
          const backX = robot.position.x - Math.sin(heading.current) * 0.20;
          const backZ = robot.position.z - Math.cos(heading.current) * 0.20;
          if (!isBlocked(backX, backZ)) {
            robot.position.x = backX;
            robot.position.z = backZ;
          }
          targetHeading.current = heading.current + Math.PI * 0.62;
          turning.current = true;
          stuckTimer.current = 0;
          wallFollowSide.current = 0;
        }
        lastPosition.current = [robot.position.x, robot.position.z];
      }
    }

    if (running && !reduced) {
      const brushSpeed = mode === "quiet" ? 8 : mode === "strong" ? 18 : 12;
      if (leftBrush.current) leftBrush.current.rotation.y += dt * brushSpeed;
      if (rightBrush.current) rightBrush.current.rotation.y -= dt * brushSpeed;
    }
  });

  return (
    <group ref={body}>
      <Cylinder at={[0, 0.13, 0]} args={[0.34, 0.34, 0.17, 48]} color="#d9ded8" />
      <Cylinder at={[0, 0.222, 0]} args={[0.315, 0.315, 0.035, 48]} color="#f4f5ef" />
      <Cylinder at={[0, 0.245, 0]} args={[0.12, 0.12, 0.012, 32]} color="#87958c" />
      <Cylinder at={[0, 0.254, 0]} args={[0.075, 0.075, 0.012, 32]} color="#34443f" />
      <mesh position={[0, 0.17, 0.325]}>
        <boxGeometry args={[0.2, 0.045, 0.025]} />
        <meshStandardMaterial color="#394843" metalness={0.45} roughness={0.3} />
      </mesh>
      <mesh position={[0, 0.174, 0.341]}>
        <boxGeometry args={[0.12, 0.012, 0.006]} />
        <meshBasicMaterial color={active ? "#79c9b0" : "#9ba69e"} />
      </mesh>
      <Cylinder at={[0, 0.29, 0]} args={[0.075, 0.075, 0.065, 24]} color="#53645c" />
      <Cylinder at={[0, 0.326, 0]} args={[0.052, 0.052, 0.012, 24]} color="#202c29" />
      <mesh position={[0, 0.334, 0]}>
        <circleGeometry args={[0.025, 24]} />
        <meshBasicMaterial color="#8ac6bd" />
      </mesh>
      <Cylinder at={[-0.29, 0.105, 0]} args={[0.085, 0.085, 0.045, 20]} rotation={[0, 0, Math.PI / 2]} color="#29332f" />
      <Cylinder at={[0.29, 0.105, 0]} args={[0.085, 0.085, 0.045, 20]} rotation={[0, 0, Math.PI / 2]} color="#29332f" />
      <Cylinder at={[0, 0.055, -0.245]} args={[0.045, 0.045, 0.035, 16]} color="#68766e" />
      <group ref={leftBrush} position={[-0.22, 0.055, 0.22]}>
        <Cylinder at={[0, 0, 0]} args={[0.025, 0.025, 0.025, 12]} color="#59675f" />
        {[0, 1, 2].map((i) => (
          <mesh key={i} position={[Math.cos((i * Math.PI * 2) / 3) * 0.085, -0.012, Math.sin((i * Math.PI * 2) / 3) * 0.085]} rotation={[0, -(i * Math.PI * 2) / 3, 0]}>
            <boxGeometry args={[0.14, 0.012, 0.012]} />
            <meshStandardMaterial color="#7d8d82" />
          </mesh>
        ))}
      </group>
      <group ref={rightBrush} position={[0.22, 0.055, 0.22]}>
        <Cylinder at={[0, 0, 0]} args={[0.025, 0.025, 0.025, 12]} color="#59675f" />
        {[0, 1, 2].map((i) => (
          <mesh key={i} position={[Math.cos((i * Math.PI * 2) / 3) * 0.085, -0.012, Math.sin((i * Math.PI * 2) / 3) * 0.085]} rotation={[0, -(i * Math.PI * 2) / 3, 0]}>
            <boxGeometry args={[0.14, 0.012, 0.012]} />
            <meshStandardMaterial color="#7d8d82" />
          </mesh>
        ))}
      </group>
    </group>
  );
}

function DayNightLighting({ clock, reduced }: { clock: DayNightState; reduced: boolean }) {
  const ambient = useRef<AmbientLight>(null);
  const hemisphere = useRef<HemisphereLight>(null);
  const sun = useRef<DirectionalLight>(null);
  const target = useMemo(() => new Object3D(), []);
  const color = useMemo(() => new Color(), []);
  useFrame((_, delta) => {
    const lighting = calculateDayNight(displayedMinute(clock));
    const alpha = reduced ? 1 : 1 - Math.exp(-delta * 3.5);
    if (ambient.current) {
      ambient.current.intensity = MathUtils.lerp(ambient.current.intensity, lighting.ambientIntensity, alpha);
      ambient.current.color.lerp(color.set(lighting.ambientColor), alpha);
    }
    if (hemisphere.current) {
      hemisphere.current.intensity = MathUtils.lerp(hemisphere.current.intensity, lighting.hemisphereIntensity, alpha);
      hemisphere.current.color.lerp(color.set(lighting.hemisphereSky), alpha);
      hemisphere.current.groundColor.lerp(color.set(lighting.hemisphereGround), alpha);
    }
    if (sun.current) {
      sun.current.position.x = MathUtils.lerp(sun.current.position.x, lighting.sunPosition[0], alpha);
      sun.current.position.y = MathUtils.lerp(sun.current.position.y, lighting.sunPosition[1], alpha);
      sun.current.position.z = MathUtils.lerp(sun.current.position.z, lighting.sunPosition[2], alpha);
      sun.current.intensity = MathUtils.lerp(sun.current.intensity, lighting.sunIntensity, alpha);
      sun.current.color.lerp(color.set(lighting.sunColor), alpha);
      target.position.set(0, 0.7, 0);
    }
  });
  return (
    <>
      <ambientLight ref={ambient} intensity={0.75} color="#fff6e6" />
      <hemisphereLight ref={hemisphere} args={["#c5e0f0", "#c3b59c", 1.25]} />
      <directionalLight
        ref={sun}
        target={target}
        position={[-10, 1, 5]}
        intensity={0}
        color="#ffd0a0"
        castShadow
        shadow-mapSize={[2048, 2048]}
        shadow-camera-left={-15}
        shadow-camera-right={15}
        shadow-camera-top={15}
        shadow-camera-bottom={-15}
        shadow-camera-near={0.1}
        shadow-camera-far={42}
        shadow-normalBias={0.045}
        shadow-bias={-0.00008}
      />
      <primitive object={target} />
    </>
  );
}

function CameraRig({ reset }: { reset: number }) {
  const controls = useRef<OrbitControlsImpl>(null);
  const { camera, size } = useThree();
  const baseZoom = Math.min(size.width / 17.5, size.height / 13.5);
  const baseZoomRef = useRef(baseZoom);

  useEffect(() => {
    camera.position.set(12, 16.5, 12);
    camera.zoom = baseZoomRef.current;
    camera.updateProjectionMatrix();
    controls.current?.target.set(0, 0.6, 0.2);
    controls.current?.update();
  }, [camera, reset]);

  useEffect(() => {
    const prevBase = baseZoomRef.current;
    if (prevBase > 0 && baseZoom > 0 && prevBase !== baseZoom) {
      const scaled = camera.zoom * (baseZoom / prevBase);
      camera.zoom = MathUtils.clamp(scaled, baseZoom * 0.55, baseZoom * 2.8);
      camera.updateProjectionMatrix();
    }
    baseZoomRef.current = baseZoom;
  }, [camera, baseZoom]);

  return (
    <OrbitControls
      ref={controls}
      makeDefault
      enablePan={false}
      enableDamping
      dampingFactor={0.08}
      minPolarAngle={Math.PI / 7}
      maxPolarAngle={Math.PI / 2.5}
      minZoom={baseZoom * 0.55}
      maxZoom={baseZoom * 2.8}
    />
  );
}

export function useReducedMotion() {
  const [reduced, setReduced] = useState(
    () => window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  );
  useEffect(() => {
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    const change = () => setReduced(media.matches);
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);
  return reduced;
}
class SceneBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? <Fallback /> : this.props.children;
  }
}
function Fallback() {
  return (
    <div className="scene-fallback">
      <b>3D 畫面暫時無法顯示</b>
      <p>瀏覽器需要支援 WebGL。你仍可使用下方設備清單與控制面板。</p>
    </div>
  );
}

export default function Scene({
  selected,
  onSelect,
  lightOn,
  lightLevel,
  lightMired,
  dayNight,
  home,
  realNow,
  reset,
  residentMode = "sit",
  onToggleResidentMode,
  isSpeaking = false,
  residentSpeech = "",
  speakerState = "idle",
  speakerReply = "",
  onSpeakerClick,
}: {
  selected: DeviceId;
  onSelect: (id: DeviceId) => void;
  lightOn: boolean;
  lightLevel: number;
  lightMired: number;
  dayNight: DayNightState;
  home: Home | null;
  realNow: number;
  reset: number;
  residentMode?: ResidentMode;
  onToggleResidentMode?: () => void;
  isSpeaking?: boolean;
  residentSpeech?: string;
  speakerState?: SpeakerState;
  speakerReply?: string;
  onSpeakerClick?: () => void;
}) {
  const reduced = useReducedMotion();
  const sceneLighting = calculateDayNight(displayedMinute(dayNight));
  const curtainTarget = home?.devices["curtain-1"]?.state?.target ?? home?.devices["curtain-1"]?.state?.position ?? 0;
  const tvState = home?.devices["tv-1"]?.state;
  const [hovered, setHovered] = useState<DeviceId | null>(null);
  const label = useRef<HTMLDivElement>(null);
  const activeLabel = hovered ?? selected;
  const pick = (id: DeviceId, at: Vec, children: ReactNode) => (
    <Pickable
      id={id}
      at={at}
      selected={selected}
      onSelect={onSelect}
      onHover={setHovered}
    >
      {children}
    </Pickable>
  );
  return (
    <SceneBoundary>
      <Suspense
        fallback={<div className="scene-fallback">正在準備你的客廳…</div>}
      >
        <div className="scene-root">
          <Canvas
            orthographic
            shadows={{ type: PCFShadowMap }}
            dpr={[1, 1.5]}
            camera={{
              position: [10, 14.942, 10],
              zoom: 50,
              near: 0.1,
              far: 100,
            }}
            gl={{
              antialias: true,
              alpha: true,
              powerPreference: "high-performance",
            }}
            fallback={<span>可透過設備清單查看家電。</span>}
          >
            <CameraRig reset={reset} />
            <LabelTracker id={activeLabel} element={label} />
            <DayNightLighting clock={dayNight} reduced={reduced} />
            <OutdoorScene clock={dayNight} reduced={reduced} />
            <Furniture />
            <ResidentAvatar
              mode={residentMode}
              isSpeaking={isSpeaking}
              speechText={residentSpeech}
              reduced={reduced}
              onToggleMode={() => onToggleResidentMode?.()}
            />
            <SmartSpeaker
              state={speakerState}
              replyText={speakerReply}
              reduced={reduced}
              onClick={() => onSpeakerClick?.()}
            />
            {pick(
              "ac-1",
              [-0.65, 2.61, -2.77],
              <AirConditioner
                running={isAnimating(
                  home?.devices["ac-1"],
                  realNow,
                  home?.clock.clock_id,
                )}
                reduced={reduced}
              />,
            )}
            {pick(
              "washer-1",
              [2.85, 0, -1.95],
              <Washer
                running={isAnimating(
                  home?.devices["washer-1"],
                  realNow,
                  home?.clock.clock_id,
                )}
                reduced={reduced}
              />,
            )}
            {pick(
              "tv-1",
              [-0.7, 1.5, -2.69],
              <>
                <Soft
                  at={[0, 0, 0]}
                  size={[2.2, 1.25, 0.09]}
                  color="#262d2a"
                  radius={0.025}
                />
                <TVScreen tvState={tvState} />
                <Block
                  at={[0, -0.75, 0]}
                  size={[0.1, 0.3, 0.08]}
                  color={dark}
                />
              </>,
            )}
            {pick(
              "curtain-1",
              [-3.9, 0, -0.35],
              <>
                <mesh position={[-0.14, 1.52, 0]}>
                  <boxGeometry args={[0.04, 2.65, 3.7]} />
                  <meshStandardMaterial
                    color={sceneLighting.window}
                    transparent
                    opacity={0.22}
                    roughness={0.08}
                    metalness={0.1}
                    depthWrite={false}
                  />
                </mesh>
                <Block
                  at={[0.05, 1.52, 0]}
                  size={[0.04, 2.65, 0.06]}
                  color="#ddd5c2"
                />
                <Block
                  at={[0.05, 1.52, -1.8]}
                  size={[0.04, 2.65, 0.06]}
                  color="#ddd5c2"
                />
                <Block
                  at={[0.05, 1.52, 1.8]}
                  size={[0.04, 2.65, 0.06]}
                  color="#ddd5c2"
                />
                <Block
                  at={[0.05, 0.2, 0]}
                  size={[0.04, 0.06, 3.65]}
                  color="#ddd5c2"
                />
                <CurtainPanels position={curtainTarget} speed={7} />
                <Block
                  at={[0.1, 2.87, 0]}
                  size={[0.08, 0.06, 4]}
                  color={wood}
                />
              </>,
            )}
            {pick(
              "bulb-1",
              [-0.55, 2.7, 0.1],
              <Lamp on={lightOn} level={lightLevel} mired={lightMired} reduced={reduced} />,
            )}
            {pick(
              "fan-1",
              [3.05, 0, 1.55],
              <Fan
                power={
                  home?.devices["fan-1"]?.fresh === true &&
                  (home?.devices["fan-1"]?.state?.power ?? false)
                }
                speed={home?.devices["fan-1"]?.state?.speed ?? 1}
                oscillate={
                  home?.devices["fan-1"]?.fresh === true &&
                  (home?.devices["fan-1"]?.state?.oscillate ?? false)
                }
                reduced={reduced}
              />,
            )}
            {pick(
              "fan-2",
              [-3.15, 0, -0.55],
              <Fan
                power={
                  home?.devices["fan-2"]?.fresh === true &&
                  (home?.devices["fan-2"]?.state?.power ?? false)
                }
                speed={home?.devices["fan-2"]?.state?.speed ?? 1}
                oscillate={
                  home?.devices["fan-2"]?.fresh === true &&
                  (home?.devices["fan-2"]?.state?.oscillate ?? false)
                }
                reduced={reduced}
              />,
            )}
            {/* Robot Vacuum */}
            {pick(
              "robot-vacuum-1",
              [1.5, 0, -2.15],
              <RobotVacuum
                status={
                  home?.devices["robot-vacuum-1"]?.fresh === true
                    ? home?.devices["robot-vacuum-1"]?.state?.status ?? "docked"
                    : "paused"
                }
                  mode={
                    home?.devices["robot-vacuum-1"]?.fresh === true
                      ? home?.devices["robot-vacuum-1"]?.state?.mode ?? "standard"
                      : "standard"
                  }
                reduced={reduced}
              />,
              )}
            {/* Robot Vacuum Charging Dock */}
            <group position={[1.5, 0, -2.78]}>
              {/* 充電座背板 */}
              <mesh
              position={[0, 0.26, -0.035]}
              castShadow
              receiveShadow
              >
                <boxGeometry args={[0.58, 0.52, 0.07]} />
                <meshStandardMaterial
                color="#d8ded7"
                roughness={0.75}
                />
                </mesh>
                {/* 地面充電底座 */}
                <mesh
                position={[0, 0.012, 0.12]}
                castShadow
                receiveShadow
                >
                  <boxGeometry args={[0.62, 0.024, 0.28]} />
                  <meshStandardMaterial
                  color="#68766e"
                  roughness={0.65}
                  />
                  </mesh>
                  {/* 金屬充電接點 */}
                  <mesh position={[0, 0.03, 0.23]}>
                    <boxGeometry args={[0.14, 0.012, 0.012]} />
                    <meshStandardMaterial
                    color="#d8bd83"
                    metalness={0.7}
                    roughness={0.3}
                    />
                    </mesh>
                    {/* 充電指示燈 */}
                    <mesh position={[0, 0.44, 0.006]}>
                      <boxGeometry args={[0.12, 0.018, 0.01]} />
                      <meshBasicMaterial color="#8ac6bd" />
                      </mesh>
                      </group>
            <mesh
              rotation={[-Math.PI / 2, 0, 0]}
              position={[0, -0.87, 0]}
              receiveShadow
            >
              <planeGeometry args={[200, 200]} />
              <shadowMaterial transparent opacity={0.1} />
            </mesh>
          </Canvas>
          <div ref={label} className="floating-scene-label" aria-hidden="true">
            <div
              className={`scene-label ${activeLabel === selected ? "is-selected" : ""}`}
            >
              <span />
              {devices.find((d) => d.id === activeLabel)!.name}
            </div>
          </div>
        </div>
      </Suspense>
    </SceneBoundary>
  );
}