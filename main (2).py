"""로봇 제작 시뮬레이터 (Streamlit) — 최소 실행형 단일 파일.

기능:
- 부품 카탈로그: 부품 6종(몸통/프레임, 모터, 집게팔, 손(그리퍼), 센서, 배터리) 3D 느낌 그림 + 설명
- 드래그 조립: 왼쪽 부품 팔레트 → 오른쪽 로봇 자리(머리/몸통/팔 2/다리 2/배터리/모터/센서)로 드래그
- 시뮬레이션: 1틱 진행(에너지 소모, 작업 수 감소), 완료/오류 판정, KPI/차트/로그
- 블루프린트: JSON 다운로드/업로드 및 검증

실행:
    pip install -r requirements.txt
    streamlit run main.py

주의:
- 드래그 앤 드롭은 브라우저 커스텀 컴포넌트(component/drag_canvas, @dnd-kit)가 처리합니다.
  해당 컴포넌트가 로드되지 않는 환경에서는 '클릭 대체 UI'로 자동 전환됩니다.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
from datetime import datetime, timezone
from typing import Any

import streamlit as st

try:
    from streamlit.components.v1 import declare_component
except Exception:  # pragma: no cover
    declare_component = None  # type: ignore


# ----------------------------------------------------------------------------
# 상수 / 카탈로그
# ----------------------------------------------------------------------------
PARTS_CATALOG: dict[str, dict[str, Any]] = {
    "frame": {
        "id": "frame",
        "name": "몸통/프레임",
        "desc": "로봇의 몸체. 모든 부품이 붙는 기본 골격입니다. 소모 전력은 0입니다.",
        "specs": {"mass": 10.0, "power": 0.0},
    },
    "motor": {
        "id": "motor",
        "name": "모터",
        "desc": "움직임을 만드는 구동 장치. 이 시뮬레이터에서는 몸통 회전/이동 동력을 담당합니다.",
        "specs": {"mass": 4.0, "power": 3.0},
    },
    "arm": {
        "id": "arm",
        "name": "집게팔",
        "desc": "물체를 집고 옮기는 팔. 소모 전력이 큰 편(7)이라 파워 예산이 넉넉해야 합니다.",
        "specs": {"mass": 8.0, "power": 7.0},
    },
    "gripper": {
        "id": "gripper",
        "name": "손(그리퍼)",
        "desc": "팔 끝에 붙어 물건을 집는 손. 팔이 있어야 실제 집기가 가능합니다.",
        "specs": {"mass": 5.0, "power": 5.0},
    },
    "vision": {
        "id": "vision",
        "name": "센서",
        "desc": "물체/위치를 확인하는 센서. 판단과 위치 인식에 쓰입니다.",
        "specs": {"mass": 2.0, "power": 2.0},
    },
    "battery": {
        "id": "battery",
        "name": "배터리",
        "desc": "에너지를 공급합니다. 누적 사용량이 용량(100)을 넘으면 상태가 오류가 됩니다.",
        "specs": {"mass": 6.0, "power": -1.0, "capacity": 100.0},
    },
}

PART_ORDER = ["frame", "motor", "arm", "gripper", "vision", "battery"]

# 로봇 자리(드래그 대상). 각 자리에는 부품 1개가 들어갑니다.
SLOTS: list[dict[str, str]] = [
    {"slotId": "head", "label": "머리", "hint": "센서를 다는 자리"},
    {"slotId": "body", "label": "몸통", "hint": "프레임을 다는 자리"},
    {"slotId": "arm_l", "label": "왼쪽 팔", "hint": "집게팔/모터"},
    {"slotId": "arm_r", "label": "오른쪽 팔", "hint": "집게팔/모터"},
    {"slotId": "leg_l", "label": "왼쪽 다리", "hint": "모터"},
    {"slotId": "leg_r", "label": "오른쪽 다리", "hint": "모터"},
    {"slotId": "battery", "label": "배터리 자리", "hint": "배터리"},
    {"slotId": "motor", "label": "모터 자리", "hint": "모터"},
    {"slotId": "sensor", "label": "센서 자리", "hint": "센서"},
]

SLOT_BY_ID = {s["slotId"]: s for s in SLOTS}

# 시뮬레이션 규칙
ENERGY_BASE_PER_TICK = 2.0
ENERGY_PER_EXTRA_PART = 0.5
TASKS_PER_TICK = 1
MAX_PARTS_PER_ROBOT = 10
MAX_ROBOTS_PER_FLEET = 10
MAX_BLUEPRINT_BYTES = 512 * 1024
MAX_LOG = 300
VALID_STATES = ("idle", "running", "done", "error")

BLUEPRINT_VERSION = "1.0"

# 데모용 프리셋: (이름, 자리별 부품, 파워 예산, 작업 수)
PRESETS: dict[str, tuple[str, dict[str, str], float, int]] = {
    "기본 (다리+모터+센서)": (
        "Alpha",
        {"head": "vision", "body": "frame", "arm_l": "arm", "arm_r": "arm",
         "leg_l": "motor", "leg_r": "motor", "battery": "battery", "motor": "motor", "sensor": "vision"},
        40.0,
        6,
    ),
    "가벼운 로봇 (모터 최소)": (
        "Beta",
        {"head": "vision", "body": "frame", "arm_l": "arm", "arm_r": "gripper",
         "leg_l": "motor", "leg_r": "motor", "battery": "battery", "motor": "motor", "sensor": "vision"},
        25.0,
        4,
    ),
    "센서 추가 (협업용)": (
        "Gamma",
        {"head": "vision", "body": "frame", "arm_l": "arm", "arm_r": "arm",
         "leg_l": "motor", "leg_r": "motor", "battery": "battery", "motor": "motor", "sensor": "vision"},
        35.0,
        5,
    ),
}


class BlueprintError(Exception):
    """블루프린트 JSON이 유효하지 않을 때."""


# ----------------------------------------------------------------------------
# 검증 / 정규화
# ----------------------------------------------------------------------------
def _num(value: Any, field: str, default: float | None = None) -> float:
    if value is None or (isinstance(value, str) and value.strip() == ""):
        if default is None:
            raise BlueprintError(f"'{field}' 값이 비어 있습니다.")
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError) as exc:
        raise BlueprintError(f"'{field}' 값이 숫자가 아닙니다: {value!r}") from exc
    if math.isnan(out) or math.isinf(out):
        raise BlueprintError(f"'{field}' 값이 유효한 숫자가 아닙니다(NaN/Infinity).")
    return out


def _str(value: Any, field: str, default: str = "", max_len: int = 120) -> str:
    if value is None:
        return default
    text = str(value).strip()
    if len(text) > max_len:
        raise BlueprintError(f"'{field}' 값이 너무 깁니다(최대 {max_len}자).")
    return text or default


def _parse_placed(raw: Any) -> dict[str, str]:
    """자리→부품 매핑을 검증."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BlueprintError("'placed' 는 객체여야 합니다(예: {\"head\": \"vision\"}).")
    out: dict[str, str] = {}
    if len(raw) > MAX_PARTS_PER_ROBOT:
        raise BlueprintError(f"부품은 최대 {MAX_PARTS_PER_ROBOT}개입니다.")
    for slot_id, part_id in raw.items():
        slot_id = _str(slot_id, "slotId", max_len=40)
        if slot_id not in SLOT_BY_ID:
            raise BlueprintError(f"알 수 없는 자리입니다: '{slot_id}'. 사용 가능: {', '.join(s['slotId'] for s in SLOTS)}")
        part_id = _str(part_id, f"placed[{slot_id}]", max_len=40)
        if part_id not in PARTS_CATALOG:
            raise BlueprintError(f"알 수 없는 부품입니다: '{part_id}'. 사용 가능: {', '.join(PART_ORDER)}")
        if part_id in out.values():
            # 같은 부품이 여러 자리에 있어도 허용(팔 2개 등), 다만 검증 메시지는 중복 오류용
            pass
        out[slot_id] = part_id
    return out


def _parse_robots(raw: Any) -> list[dict[str, Any]]:
    """fleet 배열을 검증."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BlueprintError("'fleet' 은 배열이어야 합니다.")
    if len(raw) > MAX_ROBOTS_PER_FLEET:
        raise BlueprintError(f"로봇은 최대 {MAX_ROBOTS_PER_FLEET}대입니다.")
    robots: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise BlueprintError(f"fleet[{idx}] 가 객체가 아닙니다.")
        rid = _str(entry.get("robot_id"), f"fleet[{idx}].robot_id", default=f"robot_{idx+1}", max_len=40)
        name = _str(entry.get("name"), f"fleet[{idx}].name", default=rid, max_len=60)
        placed = _parse_placed(entry.get("placed"))
        if not placed:
            raise BlueprintError(f"'{rid}' 로봇에 부품이 하나도 없습니다.")
        budget = _num(entry.get("power_budget", 20.0), f"fleet[{idx}].power_budget", default=20.0)
        if budget < 0:
            raise BlueprintError(f"'{rid}' 의 power_budget 은 0 이상이어야 합니다.")
        tasks = entry.get("tasks_remaining", entry.get("tasks", 1))
        if isinstance(tasks, bool) or not isinstance(tasks, (int, float)):
            raise BlueprintError(f"'{rid}' 의 tasks_remaining 이 숫자가 아닙니다.")
        tasks = int(tasks)
        if tasks < 0:
            raise BlueprintError(f"'{rid}' 의 tasks_remaining 은 0 이상이어야 합니다.")
        state = _str(entry.get("state", "idle"), f"fleet[{idx}].state", default="idle")
        if state not in VALID_STATES:
            raise BlueprintError(f"'{rid}' 의 state 가 올바르지 않습니다: '{state}'")
        energy_used = _num(entry.get("energy_used", 0.0), f"fleet[{idx}].energy_used", default=0.0)
        robots.append({
            "robot_id": rid,
            "name": name,
            "placed": placed,
            "power_budget": budget,
            "energy_used": energy_used,
            "tasks_remaining": tasks,
            "state": state,
        })
    return robots


def normalize_blueprint(raw: Any) -> dict[str, Any]:
    """외부/업로드 JSON을 검증·정규화."""
    if not isinstance(raw, dict):
        raise BlueprintError("최상위가 JSON 객체({...})가 아닙니다.")

    name = _str(raw.get("name"), "name", default="my_blueprint", max_len=120)
    robots = _parse_robots(raw.get("fleet"))
    if not robots:
        raise BlueprintError("'fleet' 에 로봇이 최소 1대 필요합니다.")

    global_cfg = raw.get("global", {})
    if global_cfg is None:
        global_cfg = {}
    if not isinstance(global_cfg, dict):
        raise BlueprintError("'global' 이 객체가 아닙니다.")
    tick = global_cfg.get("simulation_tick", 0)
    if isinstance(tick, bool) or not isinstance(tick, (int, float)):
        raise BlueprintError("global.simulation_tick 이 숫자가 아닙니다.")
    log = raw.get("log", [])
    if not isinstance(log, list):
        raise BlueprintError("'log' 는 배열이어야 합니다.")
    log_clean = [_str(x, f"log[{i}]", max_len=500) for i, x in enumerate(log)][-MAX_LOG:]

    return {
        "name": name,
        "version": str(raw.get("version", BLUEPRINT_VERSION))[:20],
        "fleet": robots,
        "global": {"simulation_tick": int(tick), "log": log_clean},
    }


# ----------------------------------------------------------------------------
# 계산
# ----------------------------------------------------------------------------
def mass_of(placed: dict[str, str]) -> float:
    return float(sum(PARTS_CATALOG[p]["specs"].get("mass", 0.0) for p in placed.values()))


def power_of(placed: dict[str, str]) -> float:
    """부품 소비 전력 합(배터리의 -1 포함)."""
    return float(sum(PARTS_CATALOG[p]["specs"].get("power", 0.0) for p in placed.values()))


def energy_per_tick(placed: dict[str, str]) -> float:
    """틱당 에너지 소모 = 2.0 + max(0, 부품수-1)*0.5."""
    return ENERGY_BASE_PER_TICK + max(0, len(placed) - 1) * ENERGY_PER_EXTRA_PART


def battery_capacity(placed: dict[str, str]) -> float | None:
    caps = [PARTS_CATALOG[p]["specs"]["capacity"] for p in placed.values() if "capacity" in PARTS_CATALOG[p]["specs"]]
    return float(sum(caps)) if caps else None


def build_blueprint(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": state.get("blueprint_name", "my_blueprint"),
        "version": BLUEPRINT_VERSION,
        "global": {"simulation_tick": state.get("tick", 0), "log": state.get("log", [])[-MAX_LOG:]},
        "fleet": [
            {
                "robot_id": r["robot_id"],
                "name": r["name"],
                "placed": dict(r["placed"]),
                "power_budget": r["power_budget"],
                "energy_used": r["energy_used"],
                "tasks_remaining": r["tasks_remaining"],
                "state": r["state"],
            }
            for r in state["robots"]
        ],
    }


def default_state() -> dict[str, Any]:
    preset_name = "기본 (다리+모터+센서)"
    _, placed, budget, tasks = PRESETS[preset_name]
    return {
        "blueprint_name": "my_blueprint",
        "tick": 0,
        "log": ["초기화되었습니다."],
        "robots": [
            {
                "robot_id": "robot_1",
                "name": "Alpha",
                "placed": dict(placed),
                "power_budget": budget,
                "energy_used": 0.0,
                "tasks_remaining": tasks,
                "state": "idle",
            }
        ],
    }


def ensure_state() -> dict[str, Any]:
    if "state" not in st.session_state:
        st.session_state["state"] = default_state()
    return st.session_state["state"]


def add_log(state: dict[str, Any], message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
    state["log"].append(f"[{stamp}] {message}")
    if len(state["log"]) > MAX_LOG:
        del state["log"][: len(state["log"]) - MAX_LOG]


# ----------------------------------------------------------------------------
# 시뮬레이션
# ----------------------------------------------------------------------------
def step_simulation(state: dict[str, Any]) -> None:
    state["tick"] = state.get("tick", 0) + 1
    tick = state["tick"]
    errors: list[str] = []

    for robot in state["robots"]:
        placed = robot["placed"]
        draw = energy_per_tick(placed)
        if robot["state"] in ("done", "error"):
            continue

        robot["energy_used"] = round(robot["energy_used"] + draw, 6)

        # 배터리 용량 초과
        cap = battery_capacity(placed)
        if cap is not None and robot["energy_used"] > cap:
            robot["state"] = "error"
            errors.append(f"{robot['name']}: 배터리 용량({cap:g}) 초과")
            continue

        # 파워 예산 초과: 부품 소비 전력 합(모터/팔/손/센서/프레임) > 예산
        if power_of(placed) > robot["power_budget"]:
            robot["state"] = "error"
            errors.append(f"{robot['name']}: 소비전력 {power_of(placed):g} > 예산 {robot['power_budget']:g}")
            continue

        robot["tasks_remaining"] = max(0, robot["tasks_remaining"] - TASKS_PER_TICK)
        if robot["tasks_remaining"] == 0:
            robot["state"] = "done"

    if errors:
        for robot in state["robots"]:
            if robot["state"] not in ("done", "error"):
                robot["state"] = "error"
        add_log(state, "실행 중 오류: " + " | ".join(errors))
    else:
        add_log(state, f"tick {tick} 완료 — " + ", ".join(
            f"{r['name']}:{r['tasks_remaining']}({r['state']})" for r in state["robots"]))


def run_simulation(state: dict[str, Any], ticks: int = 1) -> None:
    for _ in range(max(1, int(ticks))):
        if all(r["state"] in ("done", "error") for r in state["robots"]):
            add_log(state, "모든 로봇이 종료 상태여서 Run을 멈춥니다.")
            break
        step_simulation(state)


# ----------------------------------------------------------------------------
# SVG 부품 그림 (3D 느낌: 그림자 + 상단 하이라이트)
# ----------------------------------------------------------------------------
COLORS = {
    "frame": "#5B6B7C", "motor": "#37474F", "arm": "#2E7D32",
    "gripper": "#1565C0", "vision": "#6A1B9A", "battery": "#E65100",
}


def part_svg(part_id: str, size: int = 72) -> str:
    color = COLORS.get(part_id, "#455A64")
    s = size
    body = ""
    if part_id == "frame":
        body = (f'<rect x="{s*0.12}" y="{s*0.34}" width="{s*0.76}" height="{s*0.46}" rx="7" fill="{color}"/>'
                f'<rect x="{s*0.12}" y="{s*0.34}" width="{s*0.76}" height="{s*0.16}" rx="6" fill="#ffffff" opacity="0.18"/>')
    elif part_id == "motor":
        body = (f'<circle cx="{s/2}" cy="{s*0.54}" r="{s*0.3}" fill="{color}"/>'
                f'<circle cx="{s/2}" cy="{s*0.54}" r="{s*0.13}" fill="#ffffff" opacity="0.9"/>'
                f'<rect x="{s/2-3}" y="{s*0.12}" width="6" height="12" rx="2" fill="{color}"/>')
    elif part_id == "arm":
        body = (f'<rect x="{s/2-4}" y="{s*0.18}" width="8" height="{s*0.58}" rx="4" fill="{color}"/>'
                f'<circle cx="{s/2}" cy="{s*0.22}" r="7" fill="{color}"/>')
    elif part_id == "gripper":
        body = (f'<rect x="{s/2-4}" y="{s*0.2}" width="8" height="14" rx="3" fill="{color}"/>'
                f'<path d="M {s/2-14} {s*0.46} q 6 12 14 2 q 8 -10 14 -2" fill="none" stroke="{color}" '
                f'stroke-width="4" stroke-linecap="round"/>')
    elif part_id == "vision":
        body = (f'<rect x="{s*0.14}" y="{s*0.22}" width="{s*0.72}" height="{s*0.6}" rx="9" fill="{color}"/>'
                f'<circle cx="{s/2}" cy="{s*0.5}" r="{s*0.19}" fill="#ffffff" opacity="0.9"/>')
    else:  # battery
        body = (f'<rect x="{s*0.18}" y="{s*0.34}" width="{s*0.64}" height="{s*0.46}" rx="7" fill="{color}"/>'
                f'<rect x="{s/2-4}" y="{s*0.16}" width="8" height="12" rx="2" fill="{color}"/>')

    return (f'<svg width="{s}" height="{s}" viewBox="0 0 {s} {s}">'
            f'<ellipse cx="{s/2}" cy="{s*0.94}" rx="{s*0.3}" ry="{s*0.06}" fill="#000000" opacity="0.14"/>'
            f"{body}</svg>")


def part_card(part_id: str, size: int = 84) -> None:
    info = PARTS_CATALOG[part_id]
    specs = info["specs"]
    bits = []
    if "mass" in specs:
        bits.append(f"질량 {specs['mass']:g}")
    if "power" in specs:
        bits.append(f"전력 {specs['power']:g}")
    if "capacity" in specs:
        bits.append(f"용량 {specs['capacity']:g}")
    st.markdown(
        f'<div style="text-align:center; padding:6px; border:1px solid #d8dee6; border-radius:10px; background:#ffffff;">'
        f'<div style="font-size:{size}px; line-height:1;">{part_svg(part_id, size)}</div>'
        f'<div style="font-size:12px; font-weight:600; margin-top:2px;">{info["name"]}</div>'
        f'<div style="font-size:10px; color:#5b6b7c;">{" · ".join(bits)}</div>'
        f"</div>",
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------------
# 드래그 조립 컴포넌트 (커스텀) + 클릭 대체
# ----------------------------------------------------------------------------
def _component_dir() -> str | None:
    """드래그 캔버스 컴포넌트 폴더(프로젝트 기준). 없으면 None."""
    candidates = [
        __import__("os").path.join(
            __import__("os").path.dirname(__import__("os").path.abspath(__file__)),
            "component", "drag_canvas",
        ),
        "component/drag_canvas",
    ]
    for c in candidates:
        if __import__("os").path.isdir(c) and __import__("os").path.isfile(
            __import__("os").path.join(c, "index.html")
        ):
            return c
    return None


_COMPONENT_DIR = _component_dir()
_COMPONENT = None
_COMPONENT_TRIED = False


def _load_component(force: bool = False):
    """드래그 캔버스 컴포넌트 로드. 불가하면 None(클릭 대체 UI).

    force=True면 캐시된 실패도 다시 시도한다(파일/경로가 준비된 뒤).
    """
    global _COMPONENT, _COMPONENT_TRIED
    if _COMPONENT_TRIED and not force:
        return _COMPONENT
    _COMPONENT_TRIED = True
    if declare_component is None:
        _COMPONENT = None
        return None
    # 매 호출 시 최신 경로 재확인(개발 중 폴더가 생기는 경우 대비)
    global _COMPONENT_DIR
    _COMPONENT_DIR = _component_dir() or _COMPONENT_DIR
    if _COMPONENT_DIR is None:
        _COMPONENT = None
        return None
    try:
        _COMPONENT = declare_component("drag_canvas", path=_COMPONENT_DIR)
    except Exception:
        _COMPONENT = None
    return _COMPONENT


_COMPONENT = _load_component()


def drag_assembly(placed: dict[str, str], key: str, label: str = "") -> dict[str, str]:
    """드래그 조립 UI. 컴포넌트 미지원 시 클릭 대체 UI."""
    if st.session_state.get("retry_component"):
        _load_component(force=True)
        st.session_state["retry_component"] = False
    if _COMPONENT is not None:
        slots = [{"slotId": s["slotId"], "label": s["label"]} for s in SLOTS]
        result = _COMPONENT(placed=placed, slots=slots, label=label, key=key, default=None)
        if isinstance(result, dict) and result:
            # 검증: 알 수 없는 키 제거
            return {k: v for k, v in result.items() if k in SLOT_BY_ID}
    return click_assembly(placed, key)


def click_assembly(placed: dict[str, str], key: str) -> dict[str, str]:
    """컴포넌트 실패 시 대체 UI: 자리 선택 + 부품 선택 + 놓기/떼기."""
    out = dict(placed)
    slot_ids = [s["slotId"] for s in SLOTS]
    labels = {s["slotId"]: f"{s['label']} — {s['hint']}" for s in SLOTS}

    col1, col2, col3 = st.columns([2, 2, 1])
    with col1:
        slot_id = st.selectbox("자리 선택", slot_ids, format_func=lambda k: labels[k], key=f"{key}_slot")
    with col2:
        part_id = st.selectbox("부품 선택", PART_ORDER, key=f"{key}_part")
    with col3:
        if st.button("놓기", key=f"{key}_put"):
            out[slot_id] = part_id
    if st.button("이 자리 비우기", key=f"{key}_remove"):
        out.pop(slot_id, None)
    return out


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
def render_catalog() -> None:
    st.subheader("1. 부품 카탈로그")
    st.caption("부품을 눌러 설명을 볼 수 있습니다. 이 부품들이 아래 조립 화면에서 드래그됩니다.")
    cols = st.columns(3)
    for i, part_id in enumerate(PART_ORDER):
        info = PARTS_CATALOG[part_id]
        with cols[i % 3]:
            part_card(part_id)
            with st.expander(f"{info['name']} 설명", expanded=False):
                st.write(info["desc"])


def render_assembly(state: dict[str, Any]) -> None:
    st.subheader("2. 로봇 조립 (드래그)")
    if _COMPONENT is None:
        st.info(
            "드래그 캔버스 컴포넌트를 아직 불러오지 못해 클릭 방식으로 표시합니다. "
            "자리 선택 → 부품 선택 → '놓기'를 누르면 그 자리에 부품이 붙습니다."
        )
    st.caption("드래그 방식: 왼쪽 부품을 오른쪽 자리로 마우스로 끌어 놓으세요(같은 부품 재선택 시 제거). "
               "안 되면 사이드바의 '드래그 컴포넌트 다시 시도'를 누르세요.")

    # 로봇 추가/삭제
    col_add, col_del = st.columns([1, 1])
    with col_add:
        if st.button("➕ 로봇 추가", width="stretch"):
            if len(state["robots"]) >= MAX_ROBOTS_PER_FLEET:
                st.error(f"로봇은 최대 {MAX_ROBOTS_PER_FLEET}대까지입니다.")
            else:
                last = state["robots"][-1]
                state["robots"].append({
                    "robot_id": f"robot_{len(state['robots'])+1}",
                    "name": f"Robot_{len(state['robots'])+1}",
                    "placed": dict(last["placed"]),
                    "power_budget": last["power_budget"],
                    "energy_used": 0.0,
                    "tasks_remaining": 3,
                    "state": "idle",
                })
                add_log(state, "로봇을 추가했습니다.")
                st.rerun()
    with col_del:
        if len(state["robots"]) > 1 and st.button("🗑️ 마지막 로봇 삭제", width="stretch"):
            removed = state["robots"].pop()
            add_log(state, f"'{removed['name']}' 삭제")
            st.rerun()

    # 로봇 이름/예산 + 조립
    for index, robot in enumerate(state["robots"]):
        st.markdown(f"#### 로봇 {index+1}: {robot['name']}")
        c1, c2 = st.columns([2, 1])
        with c1:
            new_name = st.text_input("이름", value=robot["name"], key=f"name_{index}")
            if new_name != robot["name"]:
                robot["name"] = new_name[:60]
        with c2:
            new_budget = st.number_input("파워 예산", min_value=0.0, max_value=1000.0,
                                        value=float(robot["power_budget"]), step=0.5, key=f"budget_{index}")
            if new_budget != robot["power_budget"]:
                robot["power_budget"] = float(new_budget)

        # 드래그 조립 (자리별 부품 배치)
        new_placed = drag_assembly(robot["placed"], key=f"drag_{index}", label=f"로봇 {index+1} 조립")
        if new_placed != robot["placed"]:
            robot["placed"] = new_placed
            add_log(state, f"{robot['name']}: 부품 배치 변경")

        # 요약/경고
        st.caption(
            f"부품 수 {len(robot['placed'])} | 질량 {mass_of(robot['placed']):g} | "
            f"소비전력 {power_of(robot['placed']):g} | 틱당 에너지 {energy_per_tick(robot['placed']):g} | "
            f"예산 {robot['power_budget']:g} | 남은 작업 {robot['tasks_remaining']}"
        )
        if power_of(robot["placed"]) > robot["power_budget"]:
            st.error("소비 전력이 파워 예산을 초과합니다. Run 시 오류가 됩니다.")


def render_simulation(state: dict[str, Any]) -> None:
    st.subheader("3. 시뮬레이션 실행 / 결과")
    c_run, c_step, c_reset, c_ticks = st.columns([2, 2, 2, 1])
    ticks = c_ticks.number_input("틱", min_value=1, max_value=200, value=1, step=1)
    if c_run.button("▶ Run", width="stretch", type="primary"):
        run_simulation(state, ticks=int(ticks))
        st.rerun()
    if c_step.button("⏭ Step", width="stretch"):
        step_simulation(state)
        st.rerun()
    if c_reset.button("↺ Reset", width="stretch"):
        st.session_state["state"] = default_state()
        st.rerun()

    # KPI
    total_energy = sum(r["energy_used"] for r in state["robots"])
    remaining = sum(r["tasks_remaining"] for r in state["robots"])
    done = sum(1 for r in state["robots"] if r["state"] == "done")
    error = sum(1 for r in state["robots"] if r["state"] == "error")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("틱", state.get("tick", 0))
    c2.metric("총 에너지 사용", f"{total_energy:g}")
    c3.metric("남은 작업", remaining)
    c4.metric("완료 / 오류", f"{done} / {error}")

    # 표
    rows = []
    for r in state["robots"]:
        rows.append({
            "로봇": r["name"],
            "부품 수": len(r["placed"]),
            "배치": ", ".join(f"{SLOT_BY_ID[k]['label']}:{PARTS_CATALOG[v]['name']}" for k, v in r["placed"].items()),
            "예산": r["power_budget"],
            "에너지": r["energy_used"],
            "틱당": energy_per_tick(r["placed"]),
            "남은 작업": r["tasks_remaining"],
            "상태": r["state"],
        })
    st.dataframe(rows, width="stretch", hide_index=True)

    # 로그
    with st.expander("로그 보기", expanded=False):
        for line in reversed(state["log"][-50:]):
            st.write(line)


def render_blueprint_io(state: dict[str, Any]) -> None:
    st.subheader("4. 블루프린트 저장 / 불러오기")
    payload = json.dumps(build_blueprint(state), ensure_ascii=False, indent=2)

    c1, c2 = st.columns([1, 1])
    with c1:
        st.download_button(
            "⬇️ JSON 다운로드",
            data=payload.encode("utf-8"),
            file_name=f"{state.get('blueprint_name', 'blueprint')}.json",
            mime="application/json",
            width="stretch",
        )
    with c2:
        uploaded = st.file_uploader("JSON 업로드", type=["json"], key="blueprint_upload")
        if uploaded is not None:
            if uploaded.size > MAX_BLUEPRINT_BYTES:
                st.error(f"파일이 너무 큽니다(최대 {MAX_BLUEPRINT_BYTES // 1024}KB).")
            else:
                try:
                    raw = json.loads(uploaded.getvalue().decode("utf-8"))
                    normalized = normalize_blueprint(raw)
                    st.session_state["state"] = {
                        "blueprint_name": normalized["name"],
                        "tick": normalized["global"]["simulation_tick"],
                        "log": normalized["global"]["log"] or ["블루프린트 로드 완료"],
                        "robots": normalized["fleet"],
                    }
                    st.success("블루프린트를 불러왔습니다.")
                    st.rerun()
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    st.error(f"JSON 파싱 실패: {exc}")
                except BlueprintError as exc:
                    st.error(f"블루프린트 검증 실패: {exc}")
                except Exception as exc:  # noqa: BLE001
                    st.error(f"불러오기 중 알 수 없는 오류: {exc}")

    with st.expander("현재 블루프린트 JSON 보기"):
        st.code(payload, language="json")


def main() -> None:
    st.set_page_config(page_title="로봇 제작 시뮬레이터", page_icon="🤖", layout="wide")
    st.title("🤖 로봇 제작 시뮬레이터")
    st.caption("부품을 살펴보고 → 드래그로 로봇에 조립하고 → Run/Step으로 결과를 확인합니다. 한 화면에서 진행됩니다.")

    state = ensure_state()

    # 사이드바: 프리셋 + 초기화
    with st.sidebar:
        st.header("설정")
        preset = st.selectbox("프리셋", ["직접 조립"] + list(PRESETS.keys()))
        if st.button("프리셋 적용", width="stretch"):
            if preset != "직접 조립":
                name, placed, budget, tasks = PRESETS[preset]
                st.session_state["state"] = {
                    "blueprint_name": f"preset_{preset[:12]}",
                    "tick": 0,
                    "log": [f"프리셋 적용: {preset}"],
                    "robots": [{
                        "robot_id": "robot_1",
                        "name": name,
                        "placed": dict(placed),
                        "power_budget": budget,
                        "energy_used": 0.0,
                        "tasks_remaining": tasks,
                        "state": "idle",
                    }],
                }
                st.rerun()
        st.divider()
        if st.button("↺ 초기 상태로", width="stretch"):
            st.session_state["state"] = default_state()
            st.rerun()
        st.divider()
        if st.button("⚙️ 드래그 컴포넌트 다시 시도", use_container_width=True):
            st.session_state["retry_component"] = True
        st.caption("상태는 브라우저 세션에만 저장됩니다.")

    render_catalog()
    st.divider()
    render_assembly(state)
    st.divider()
    render_simulation(state)
    st.divider()
    render_blueprint_io(state)


if __name__ == "__main__":
    main()
