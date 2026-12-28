"""Declared agent responsibilities and device-scoped capabilities."""

import json
from pathlib import Path
from smart_home_energy.core.paths import DATA_DIR, PROJECT_ROOT


CAPABILITY_PATHS = (
    PROJECT_ROOT / "config" / "device_capabilities.json",
    DATA_DIR / "device_capabilities.json",
)


def agent_roles():
    source = next((path for path in CAPABILITY_PATHS if path.exists()), None)
    if source is None:
        raise ValueError("找不到 Agent 權責登錄")
    roles = json.loads(source.read_text(encoding="utf-8"))
    required = {"Main Agent", "Washer Agent", "AC Agent", "Light Agent", "TV Agent", "Curtain Agent", "Fan Agent", "Robot Vacuum Agent", "Controller"}
    if set(roles) != required:
        raise ValueError("Agent 權責登錄缺少必要角色")
    known = {"washer-1", "ac-1", "bulb-1", "tv-1", "curtain-1", "fan-1", "fan-2", "robot-vacuum-1"}
    for name, policy in roles.items():
        if set(policy) != {"devices", "can", "cannot"} or any(not isinstance(policy[key], list) for key in policy):
            raise ValueError(f"{name} 權責格式不合法")
        if not set(policy["devices"]) <= known or set(policy["can"]) & set(policy["cannot"]):
            raise ValueError(f"{name} 權責內容不合法")
    return roles
