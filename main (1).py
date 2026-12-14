"""main.py — 로봇 제작 시뮬레이터 (Streamlit MVP)

실행:
    pip install -r requirements.txt
    streamlit run main.py

설계 원칙:
- 헤드리스(서버/컨테이너) 환경에서 동작. 로컬 파일 쓰기 없이 JSON 다운로드/업로드 중심.
- 모든 상태는 st.session_state에만 보관(재시작 시 초기화).
- 업로드된 JSON은 반드시 검증 후 사용하며, 실패 시 친절한 오류 표시.
- 난수/타이밍 의존 없음(결정론적). 시뮬레이션 틱은 수동으로 진행.
"""
from __future__ import annotations

import io
import json
import math
from datetime import datetime, timezone
from typing import Any

import streamlit as st

# ----------------------------------------------------------------------------
# 1. 상수 / 부품 카탈로그 / 시뮬레이션 상수
# ----------------------------------------------------------------------------

# parts: {id: {name, category, specs:{mass, power, capacity?}}}
PARTS_CATALOG: dict[str, dict[str, Any]] = {
    "frame": {
        "id": "frame",
        "name": "Base Frame",
        "category": "구조",
        "specs": {"mass": 10.0, "power": 0.0},
    },
    "gripper": {
        "id": "gripper",
        "name": "Gripper",
        "category": "말단",
        "specs": {"mass": 5.0, "power": 5.0},
    },
    "arm": {
        "id": "arm",
        "name": "Arm Actuator",
        "category": "구동부",
        "specs": {"mass": 8.0, "power": 7.0},
    },
    "vision": {
        "id": "vision",
        "name": "Vision Sensor",
        "category": "센서",
        "specs": {"mass": 2.0, "power": 2.0},
    },
    "battery": {
        "id": "battery",
        "name": "Li-ion Battery",
        "category": "전원",
        "specs": {"mass": 6.0, "power": -1.0, "capacity": 100.0},
    },
}

CATALOG_ORDER = ["frame", "arm", "gripper", "vision", "battery"]

# 시뮬레이션 규칙 (요청서의 예시 상수)
ENERGY_BASE_PER_TICK = 2.0
ENERGY_PER_EXTRA_PART = 0.5
TASKS_PER_TICK = 1
MAX_TICKS_PER_RUN = 10_000          # 폭주 방지
MAX_PARTS_PER_ROBOT = 10
MAX_ROBOTS_PER_FLEET = 10
MAX_BLUEPRINT_BYTES = 512 * 1024     # 512KB
MAX_PART_ID_LEN = 40
MAX_ROBOT_NAME_LEN = 60
MAX_BLUEPRINT_NAME_LEN = 120
VALID_STATES = ("idle", "running", "done", "error")

# 시나리오 프리셋: (로봇 이름, part ids, power budget, tasks)
SCENARIOS: dict[str, tuple[str, list[str], float, int]] = {
    "단일 로봇 (기본)": ("Alpha", ["frame", "arm", "gripper"], 20.0, 5),
    "단일 로봇 (비전 추가)": ("Alpha", ["frame", "arm", "gripper", "vision"], 20.0, 8),
    "플릿 2대 (조립/분류)": ("Alpha", ["frame", "arm", "gripper", "battery"], 30.0, 6),
    "플릿 2대 (센서 추가)": ("Bravo", ["frame", "arm", "gripper", "vision", "battery"], 30.0, 6),
}

BLUEPRINT_VERSION = "1.0"

# 부품 설명 (초보자용): 한 줄 요약 + 상세 설명
PARTS_DESCRIPTION: dict[str, dict[str, str]] = {
    "frame": {
        "summary": "로봇의 몸통이 되는 기본 프레임. 반드시 1개 필요합니다.",
        "detail": (
            "모든 부품이 붙는 바닥/골격입니다. 없으면 로봇이 형태를 유지하지 못하므로 "
            "앱이 자동으로 추가합니다. 무게(질량)의 대부분을 차지하지만 소모 전력은 0입니다."
        ),
    },
    "arm": {
        "summary": "물건을 집거나 옮기는 구동 장치(관절/암).",
        "detail": (
            "로봇이 실제로 '일을 하게' 만드는 부품입니다. 소모 전력이 7로 가장 큰 편이라 "
            "파워 예산이 넉넉해야 정상 동작합니다. 조립/분류 같은 작업의 핵심 부품입니다."
        ),
    },
    "gripper": {
        "summary": "물건을 집는 집게(말단 도구).",
        "detail": (
            "암(arm)과 함께 쓰면 집기 → 옮기기가 가능해집니다. 단독으로는 움직임만 있고 "
            "집을 수단이 없습니다. 소모 전력 5."
        ),
    },
    "vision": {
        "summary": "물체/위치를 눈으로 확인하는 센서.",
        "detail": (
            "무엇을 어디서 잡아야 하는지 '판단'에 필요한 정보 제공용입니다. "
            "시뮬레이션에서는 소모 전력 2의 가벼운 부품이며, 정확도/속도 같은 수치는 MVP에서 확장 예정입니다."
        ),
    },
    "battery": {
        "summary": "에너지를 공급하는 배터리(용량 100).",
        "detail": (
            "로봇이 쓰는 에너지를 공급합니다. 누적 에너지 사용이 용량(100)을 넘으면 "
            '상태가 error가 됩니다. 소모 전력은 -1로 표시되어 다른 부품과 합산됩니다.'
        ),
    },
}


# ----------------------------------------------------------------------------
# 2. 유틸: 검증 / 정규화
# ----------------------------------------------------------------------------
class BlueprintError(Exception):
    """사용자 입력(블루프린트 JSON)이 유효하지 않을 때 발생."""


def _num(value: Any, field: str, default: float | None = None) -> float:
    """숫자 변환 실패 시 기본값 또는 BlueprintError."""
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


def _str(value: Any, field: str, default: str = "", max_len: int = MAX_PART_ID_LEN) -> str:
    if value is None:
        return default
    text = str(value).strip()
    if len(text) > max_len:
        raise BlueprintError(f"'{field}' 값이 너무 깁니다(최대 {max_len}자).")
    return text or default


def _parse_parts(raw: Any) -> list[str]:
    """parts 배열을 part id 문자열 목록으로 정규화. 객체 배열도 허용."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise BlueprintError("fleet[].parts 는 배열이어야 합니다.")
    if len(raw) > MAX_PARTS_PER_ROBOT:
        raise BlueprintError(
            f"로봇당 부품은 최대 {MAX_PARTS_PER_ROBOT}개입니다(요청: {len(raw)}개)."
        )
    out: list[str] = []
    for idx, item in enumerate(raw):
        if isinstance(item, str):
            part_id = _str(item, f"parts[{idx}]", max_len=MAX_PART_ID_LEN)
        elif isinstance(item, dict):
            part_id = _str(item.get("id"), f"parts[{idx}].id", max_len=MAX_PART_ID_LEN)
        else:
            raise BlueprintError(f"parts[{idx}] 는 문자열 또는 객체여야 합니다.")
        if part_id not in PARTS_CATALOG:
            raise BlueprintError(
                f"알 수 없는 부품 id입니다: '{part_id}'. 사용 가능: {', '.join(CATALOG_ORDER)}"
            )
        if part_id in out:
            raise BlueprintError(f"부품이 중복되었습니다: '{part_id}'.")
        out.append(part_id)
    return out


def normalize_blueprint(raw: Any) -> dict[str, Any]:
    """외부/업로드 JSON을 검증·정규화해 내부 모델(로봇 리스트)로 변환."""
    if not isinstance(raw, dict):
        raise BlueprintError("최상위가 JSON 객체({...})가 아닙니다.")

    name = _str(raw.get("name"), "name", default="my_blueprint", max_len=MAX_BLUEPRINT_NAME_LEN)
    version = str(raw.get("version", BLUEPRINT_VERSION))[:20]

    # 단일 로봇 허용: robot 또는 fleet
    fleet_raw = raw.get("fleet")
    single_raw = raw.get("robot")
    if fleet_raw is None and single_raw is not None:
        fleet_raw = [single_raw]
    if fleet_raw is None:
        raise BlueprintError("'fleet' 또는 'robot' 필드가 필요합니다.")
    if not isinstance(fleet_raw, list):
        raise BlueprintError("'fleet' 은 배열이어야 합니다.")
    if not fleet_raw:
        raise BlueprintError("fleet 이 비어 있습니다. 로봇이 최소 1대 필요합니다.")
    if len(fleet_raw) > MAX_ROBOTS_PER_FLEET:
        raise BlueprintError(f"로봇은 최대 {MAX_ROBOTS_PER_FLEET}대까지 가능합니다.")

    robots: list[dict[str, Any]] = []
    for idx, entry in enumerate(fleet_raw):
        if not isinstance(entry, dict):
            raise BlueprintError(f"fleet[{idx}] 가 객체가 아닙니다.")
        rid = _str(entry.get("robot_id"), f"fleet[{idx}].robot_id", default=f"robot_{idx+1}",
                   max_len=40)
        rname = _str(entry.get("name"), f"fleet[{idx}].name", default=rid, max_len=MAX_ROBOT_NAME_LEN)
        parts = _parse_parts(entry.get("parts"))
        if not parts:
            raise BlueprintError(f"'{rid}' 로봇에 부품이 하나도 없습니다.")
        power_budget = _num(entry.get("power_budget", 20.0), f"fleet[{idx}].power_budget", default=20.0)
        if power_budget < 0:
            raise BlueprintError(f"'{rid}' 의 power_budget 은 0 이상이어야 합니다.")
        energy_used = _num(entry.get("energy_used", 0.0), f"fleet[{idx}].energy_used", default=0.0)
        tasks_remaining = entry.get("tasks_remaining", entry.get("tasks", 1))
        if isinstance(tasks_remaining, bool) or not isinstance(tasks_remaining, (int, float)):
            raise BlueprintError(f"'{rid}' 의 tasks_remaining 이 숫자가 아닙니다.")
        tasks_remaining = int(tasks_remaining)
        if tasks_remaining < 0:
            raise BlueprintError(f"'{rid}' 의 tasks_remaining 은 0 이상이어야 합니다.")
        state = _str(entry.get("state", "idle"), f"fleet[{idx}].state", default="idle")
        if state not in VALID_STATES:
            raise BlueprintError(
                f"'{rid}' 의 state 가 올바르지 않습니다: '{state}' (허용: {', '.join(VALID_STATES)})"
            )
        robots.append(
            {
                "robot_id": rid,
                "name": rname,
                "parts": parts,
                "power_budget": power_budget,
                "energy_used": energy_used,
                "tasks_remaining": tasks_remaining,
                "state": state,
                "history": entry.get("history", []),
            }
        )

    # 전역 기본값
    global_cfg = raw.get("global")
    if global_cfg is None:
        global_cfg = {}
    if not isinstance(global_cfg, dict):
        raise BlueprintError("'global' 이 객체가 아닙니다.")
    sim_tick = global_cfg.get("simulation_tick", 0)
    if isinstance(sim_tick, bool) or not isinstance(sim_tick, (int, float)):
        raise BlueprintError("global.simulation_tick 이 숫자가 아닙니다.")
    log_raw = raw.get("log", [])
    if not isinstance(log_raw, list):
        raise BlueprintError("log 는 배열이어야 합니다.")
    log = [_str(x, f"log[{i}]", max_len=500) for i, x in enumerate(log_raw)][-100:]

    return {
        "name": name,
        "version": version,
        "fleet": robots,
        "global": {"simulation_tick": int(sim_tick), "log": log},
    }


def robot_mass(parts: list[str]) -> float:
    return float(sum(PARTS_CATALOG[p]["specs"]["mass"] for p in parts))


def robot_power_draw(parts: list[str]) -> float:
    """로봇이 한 틱에 소비하는 전력(음수는 충전 역할)."""
    return float(max(0.0, sum(PARTS_CATALOG[p]["specs"]["power"] for p in parts)))


def energy_per_tick(parts: list[str]) -> float:
    """에너지 소모 = 2.0 + max(0, 부품수-1) * 0.5 (요청서 규칙)."""
    return ENERGY_BASE_PER_TICK + max(0, len(parts) - 1) * ENERGY_PER_EXTRA_PART


def fleet_capacity(robots: list[dict[str, Any]]) -> float:
    """배터리가 있으면 그 용량 합, 없으면 None(용량 개념 없음)."""
    total = 0.0
    found = False
    for r in robots:
        specs = [PARTS_CATALOG[p]["specs"] for p in r["parts"]]
        caps = [s["capacity"] for s in specs if "capacity" in s]
        if caps:
            total += float(sum(caps))
            found = True
    return total if found else None


def build_blueprint(state: dict[str, Any]) -> dict[str, Any]:
    """session_state -> 저장용 JSON(블루프린트) 딕셔너리."""
    return {
        "name": state.get("blueprint_name", "my_blueprint"),
        "version": BLUEPRINT_VERSION,
        "global": {"simulation_tick": state.get("tick", 0), "log": state.get("log", [])[-200:]},
        "fleet": [
            {
                "robot_id": r["robot_id"],
                "name": r["name"],
                "parts": list(r["parts"]),
                "power_budget": r["power_budget"],
                "energy_used": r["energy_used"],
                "tasks_remaining": r["tasks_remaining"],
                "state": r["state"],
            }
            for r in state["robots"]
        ],
    }


def part_html(pid: str, size: int = 44) -> str:
    """부품 모양을 그리는 간단한 SVG (외부 이미지/폰트 불필요)."""
    info = PARTS_CATALOG[pid]
    color = {
        "frame": "#5B6B7C",
        "arm": "#2E7D32",
        "gripper": "#1565C0",
        "vision": "#6A1B9A",
        "battery": "#E65100",
    }.get(pid, "#455A64")
    if pid == "frame":
        body = f'<rect x="6" y="14" width="{size-12}" height="{size-24}" rx="6" fill="{color}"/>'
    elif pid == "arm":
        body = (
            f'<rect x="{size//2-5}" y="8" width="10" height="{size-16}" rx="4" fill="{color}"/>'
            f'<circle cx="{size//2}" cy="14" r="6" fill="{color}"/>'
        )
    elif pid == "gripper":
        body = (
            f'<rect x="{size//2-5}" y="10" width="10" height="14" rx="3" fill="{color}"/>'
            f'<path d="M {size//2-14} {24} q 6 12 14 2 q 8 -10 14 -2" fill="none" stroke="{color}" stroke-width="4" stroke-linecap="round"/>'
        )
    elif pid == "vision":
        body = (
            f'<rect x="8" y="10" width="{size-16}" height="{size-20}" rx="8" fill="{color}"/>'
            f'<circle cx="{size//2}" cy="{size//2}" r="{size//5}" fill="white" opacity="0.9"/>'
        )
    else:  # battery
        body = (
            f'<rect x="10" y="16" width="{size-20}" height="{size-32}" rx="6" fill="{color}"/>'
            f'<rect x="{size//2-4}" y="8" width="8" height="10" rx="2" fill="{color}"/>'
        )
    label = info["name"].split()[0]
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}">'
        f'{body}<text x="{size//2}" y="{size-4}" font-size="10" text-anchor="middle" fill="white">{label}</text></svg>'
    )


def parts_svg(parts: list[str], w: int = 420, h: int = 220) -> str:
    """로봇 조립 모습: frame 바닥에 부품을 위/아래로 배치."""
    if not parts:
        return f'<svg width="{w}" height="{h}"><text x="{w//2}" y="{h//2}" font-size="14" text-anchor="middle" fill="#888">부품을 드래그해 올려보세요</text></svg>'
    order = [p for p in CATALOG_ORDER if p in parts]
    n = len(order)
    gap = 18
    slot = min(70, (w - 60) // max(1, n))
    y_base = h - 44
    parts_svg_markup = []
    for i, pid in enumerate(order):
        cx = 50 + i * (w - 100) / max(1, n - 1) if n > 1 else w // 2
        cy = y_base - slot // 2
        parts_svg_markup.append(
            f'<g transform="translate({cx-slot//2:.1f},{cy})">{part_html(pid, min(slot, 56))}</g>'
        )
    # 프레임 바닥
    parts_svg_markup.append(
        f'<rect x="20" y="{y_base}" width="{w-40}" height="16" rx="6" fill="#37474F"/>'
    )
    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        + "".join(parts_svg_markup)
        + "</svg>"
    )


def render_parts_catalog() -> None:
    """부품 모양 + 설명 창. 클릭(체크) 또는 "설명 보기"로 상세 확인."""
    st.markdown("### 🧩 부품 카탈로그 (모양을 눌러 설명 보기)")
    cols = st.columns(3)
    chosen: list[str] = []
    for i, pid in enumerate(CATALOG_ORDER):
        info = PARTS_CATALOG[pid]
        desc = PARTS_DESCRIPTION[pid]
        spec = info["specs"]
        with cols[i % 3]:
            st.markdown(part_html(pid, 64), unsafe_allow_html=True)
            st.markdown(f"**{info['name']}** · `{pid}`")
            st.caption(
                f"질량 {spec['mass']:g} / 전력 {spec['power']:g}"
                + (f" / 용량 {spec['capacity']:g}" if "capacity" in spec else "")
            )
            if st.button("설명 보기", key=f"desc_{pid}", width="stretch"):
                st.session_state["show_part_desc"] = pid
            if st.session_state.get("show_part_desc") == pid:
                with st.container(border=True):
                    st.markdown(f"**{info['name']} — {desc['summary']}")
                    st.write(desc["detail"])
                    if st.button("닫기", key=f"close_desc_{pid}"):
                        st.session_state["show_part_desc"] = None
                        st.rerun()


def render_drag_assembly(state: dict[str, Any], index: int) -> None:
    """드래그 조립: 팔레트에서 끌어다 로봇 영역에 놓기(클릭 선택 방식도 지원).

    Streamlit 네이티브 위젯만으로는 브라우저 드래그 앤 드롭을 직접 받을 수 없어서,
    '부품 목록에서 선택 → 로봇 영역에 드롭' 방식으로 같은 조작을 구현합니다.
    실제 브라우저 DnD가 필요하면 해당 부분만 custom component로 교체합니다.
    """
    robot = state["robots"][index]
    st.markdown(f"#### 🤖 로봇 {index+1} — 드래그/클릭으로 조립")

    col_palette, col_robot = st.columns([1, 2])
    with col_palette:
        st.markdown("**부품 팔레트** (끌어오듯 선택)")
        for pid in CATALOG_ORDER:
            info = PARTS_CATALOG[pid]
            label = f"{info['name']} ({pid})"
            if st.button(label, key=f"palette_{index}_{pid}", width="stretch"):
                if pid in robot["parts"]:
                    robot["parts"].remove(pid)
                    add_log(state, f"{robot['name']}: {info['name']} 제거")
                else:
                    if len(robot["parts"]) >= MAX_PARTS_PER_ROBOT:
                        st.warning(f"부품은 최대 {MAX_PARTS_PER_ROBOT}개까지입니다.")
                    else:
                        robot["parts"].append(pid)
                        add_log(state, f"{robot['name']}: {info['name']} 추가")
                st.rerun()

    with col_robot:
        st.markdown("**로봇 영역** (여기에 놓인 부품이 구성)")
        st.markdown(parts_svg(robot["parts"]), unsafe_allow_html=True)
        if robot["parts"]:
            st.caption("배치 순서: " + " → ".join(robot["parts"]))
        else:
            st.info("왼쪽 팔레트에서 부품을 눌러 이 로봇에 올려보세요.")
        if st.button("이 로봇 초기화(부품 비우기)", key=f"clear_parts_{index}", width="stretch"):
            robot["parts"] = []
            add_log(state, f"{robot['name']}: 부품 비움")
            st.rerun()


def default_state() -> dict[str, Any]:
    """앱 최초 상태 / Reset 직후 상태."""
    return {
        "blueprint_name": "my_blueprint",
        "tick": 0,
        "log": ["초기화되었습니다."],
        "robots": [
            {
                "robot_id": "robot_1",
                "name": "Alpha",
                "parts": ["frame", "arm", "gripper"],
                "power_budget": 20.0,
                "energy_used": 0.0,
                "tasks_remaining": 5,
                "state": "idle",
                "history": [],
            }
        ],
    }


def ensure_state() -> dict[str, Any]:
    if "state" not in st.session_state:
        st.session_state["state"] = default_state()
    return st.session_state["state"]


# ----------------------------------------------------------------------------
# 3. 시뮬레이션 동작
# ----------------------------------------------------------------------------
def add_log(state: dict[str, Any], message: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
    state["log"].append(f"[{stamp}] {message}")
    if len(state["log"]) > 300:
        del state["log"][: len(state["log"]) - 300]


def step_simulation(state: dict[str, Any]) -> None:
    """한 틱 진행. 모든 로봇에 대해 결정론적으로 수행."""
    tick = state.get("tick", 0) + 1
    state["tick"] = tick
    errors: list[str] = []

    for robot in state["robots"]:
        parts = robot["parts"]
        draw = energy_per_tick(parts)
        if draw <= 0:
            errors.append(f"{robot['name']}: 소비 전력이 0입니다.")
            continue
        if robot["state"] == "done":
            continue
        if robot["state"] == "error":
            continue

        robot["energy_used"] = round(robot["energy_used"] + draw, 6)

        # 에너지 제약/용량 검사
        capacity = fleet_capacity(state["robots"])
        # 배터리 용량이 있는 경우, 전체 에너지 사용량이 용량을 넘으면 경고(개별 판정은 단순화)
        if capacity is not None and robot["energy_used"] > capacity:
            robot["state"] = "error"
            errors.append(f"{robot['name']}: 배터리 용량({capacity:g}) 초과 → error.")
            continue

        # 파워 예산 검사: 부품 소비 전력 합이 예산을 넘으면 error
        if robot_power_draw(parts) > robot["power_budget"]:
            robot["state"] = "error"
            errors.append(
                f"{robot['name']}: 소비 전력 {robot_power_draw(parts):g} > 예산 {robot['power_budget']:g} → error."
            )
            continue

        # 작업 진행
        robot["tasks_remaining"] = max(0, robot["tasks_remaining"] - TASKS_PER_TICK)
        if robot["tasks_remaining"] == 0:
            robot["state"] = "done"
        elif tick >= MAX_TICKS_PER_RUN:
            robot["state"] = "error"
            errors.append(f"{robot['name']}: 최대 틱({MAX_TICKS_PER_RUN}) 초과 → error.")

    # 모든 로봇이 done/error면 루프 종료 표시
    if errors:
        for robot in state["robots"]:
            if robot["state"] not in ("done", "error"):
                robot["state"] = "error"
        add_log(state, "실행 중 오류: " + " | ".join(errors))
    else:
        add_log(state, f"tick {tick} 완료 — 남은 작업: " +
                 ", ".join(f"{r['name']}:{r['tasks_remaining']}" for r in state["robots"]))

    # 전체 플릿 상태 정리(모두 done이면 done 유지, 하나라도 error면 전체 error 아님 유지)
    if all(r["state"] == "done" for r in state["robots"]):
        add_log(state, "모든 로봇 완료(done).")
    elif all(r["state"] == "error" for r in state["robots"]):
        add_log(state, "모든 로봇이 error 상태입니다.")


def run_simulation(state: dict[str, Any], ticks: int = 1) -> None:
    for _ in range(max(1, int(ticks))):
        if all(r["state"] in ("done", "error") for r in state["robots"]):
            add_log(state, "모든 로봇이 종료 상태여서 Run을 멈춥니다.")
            break
        step_simulation(state)


# ----------------------------------------------------------------------------
# 4. UI 컴포넌트
# ----------------------------------------------------------------------------
def render_sidebar(state: dict[str, Any]) -> None:
    st.sidebar.header("⚙️ 설정 / 시나리오")
    scenario = st.sidebar.selectbox("프리셋 시나리오", list(SCENARIOS.keys()), key="scenario_select")
    if st.sidebar.button("프리셋 적용", width="stretch"):
        name, parts, budget, tasks = SCENARIOS[scenario]
        st.session_state["state"] = {
            "blueprint_name": f"preset_{scenario[:12]}",
            "tick": 0,
            "log": [f"프리셋 적용: {scenario}"],
            "robots": [
                {
                    "robot_id": "robot_1",
                    "name": name,
                    "parts": list(parts),
                    "power_budget": budget,
                    "energy_used": 0.0,
                    "tasks_remaining": tasks,
                    "state": "idle",
                    "history": [],
                }
            ],
        }
        st.rerun()

    st.sidebar.divider()
    st.sidebar.subheader("블루프린트")
    st.sidebar.text_input("블루프린트 이름", key="blueprint_name_input", value=state["blueprint_name"])

    st.sidebar.divider()
    st.sidebar.subheader("시뮬레이션")
    ticks = st.sidebar.number_input("Run 틱 수", min_value=1, max_value=200, value=1, step=1)
    col_a, col_b = st.sidebar.columns(2)
    if col_a.button("▶ Run", width="stretch", type="primary"):
        run_simulation(state, ticks=ticks)
        st.rerun()
    if col_b.button("⏭ Step", width="stretch"):
        step_simulation(state)
        st.rerun()

    if st.sidebar.button("↺ Reset", width="stretch"):
        st.session_state["state"] = default_state()
        st.rerun()

    st.sidebar.divider()
    st.sidebar.caption("저장은 다운로드 버튼, 불러오기는 업로드 버튼을 사용하세요.")


def kpi_cards(state: dict[str, Any]) -> None:
    robots = state["robots"]
    total_energy = sum(r["energy_used"] for r in robots)
    remaining_tasks = sum(r["tasks_remaining"] for r in robots)
    done = sum(1 for r in robots if r["state"] == "done")
    error = sum(1 for r in robots if r["state"] == "error")
    capacity = fleet_capacity(robots)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("틱", state.get("tick", 0))
    c2.metric("총 에너지 사용", f"{total_energy:g}")
    c3.metric("남은 작업", remaining_tasks)
    c4.metric("완료 / 오류", f"{done} / {error}")

    if capacity is not None:
        st.info(f"배터리 용량 합: {capacity:g} (에너지 사용 {total_energy:g})")
    else:
        st.caption("배터리 부품이 없어 용량 KPI는 표시하지 않습니다.")


def visualize(state: dict[str, Any]) -> None:
    """로봇별 에너지/남은 작업 시각화 (Streamlit 네이티브 차트)."""
    robots = state["robots"]
    if not robots:
        st.warning("로봇이 없습니다.")
        return

    names = [r["name"] for r in robots]
    energies = [r["energy_used"] for r in robots]
    tasks = [r["tasks_remaining"] for r in robots]

    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**로봇별 누적 에너지 사용**")
        st.bar_chart({"에너지 사용": dict(zip(names, energies))}, horizontal=True)
    with col2:
        st.markdown("**로봇별 남은 작업**")
        st.bar_chart({"남은 작업": dict(zip(names, tasks))}, horizontal=True)

    # 상태 표
    rows = []
    for r in robots:
        rows.append(
            {
                "로봇": r["name"],
                "부품 수": len(r["parts"]),
                "부품": ", ".join(r["parts"]),
                "예산": r["power_budget"],
                "에너지 사용": r["energy_used"],
                "틱당 소모": energy_per_tick(r["parts"]),
                "남은 작업": r["tasks_remaining"],
                "상태": r["state"],
            }
        )
    st.dataframe(rows, width="stretch", hide_index=True)


def render_blueprint_io(state: dict[str, Any]) -> None:
    st.subheader("💾 블루프린트 저장 / 불러오기")
    blueprint = build_blueprint(state)
    payload = json.dumps(blueprint, ensure_ascii=False, indent=2)

    col1, col2 = st.columns([1, 1])
    with col1:
        st.download_button(
            "⬇️ JSON 다운로드",
            data=payload.encode("utf-8"),
            file_name=f"{state.get('blueprint_name', 'blueprint')}.json",
            mime="application/json",
            width="stretch",
        )
    with col2:
        uploaded = st.file_uploader("JSON 업로드", type=["json"], key="blueprint_upload")
        if uploaded is not None:
            if uploaded.size > MAX_BLUEPRINT_BYTES:
                st.error(f"파일이 너무 큽니다(최대 {MAX_BLUEPRINT_BYTES // 1024}KB).")
            else:
                try:
                    raw = json.loads(uploaded.getvalue().decode("utf-8"))
                    normalized = normalize_blueprint(raw)
                    # 로드는 상태 전체를 교체(로그/틱 포함)
                    st.session_state["state"] = {
                        "blueprint_name": normalized["name"],
                        "tick": normalized["global"]["simulation_tick"],
                        "log": normalized["global"]["log"] or ["블루프린트 로드 완료"],
                        "robots": normalized["fleet"],
                    }
                    st.success("블루프린트를 불러왔습니다.\n\n로봇 구성/KPI는 새로 고침 후 반영됩니다.")
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    st.error(f"JSON 파싱 실패: {exc}")
                except BlueprintError as exc:
                    st.error(f"블루프린트 검증 실패: {exc}")
                except Exception as exc:  # noqa: BLE001 - 사용자에게 친절히
                    st.error(f"불러오기 중 알 수 없는 오류: {exc}")

    with st.expander("현재 블루프린트 JSON 보기"):
        st.code(payload, language="json")


def main() -> None:
    st.set_page_config(page_title="로봇 제작 시뮬레이터", page_icon="🤖", layout="wide")
    st.title("🤖 로봇 제작 시뮬레이터")
    st.caption(
        "① 부품 카탈로그에서 설명을 확인하고 → ② 부품을 로봇에 올려 조립하고 → "
        "③ Run/Step으로 결과를 확인합니다. 모든 조작은 한 화면에서 끝납니다."
    )

    state = ensure_state()
    render_sidebar(state)

    # 1) 부품 카탈로그 + 설명 창
    st.subheader("1. 부품 카탈로그 (설명 보기)")
    render_parts_catalog()

    st.divider()
    # 2) 드래그 조립 (한 화면에서 로봇별)
    st.subheader("2. 로봇 조립 (드래그/클릭으로 부품 올리기)")
    col_add, col_del = st.columns([1, 1])
    if col_add.button("➕ 로봇 추가", width="stretch"):
        if len(state["robots"]) >= MAX_ROBOTS_PER_FLEET:
            st.error(f"로봇은 최대 {MAX_ROBOTS_PER_FLEET}대까지 추가할 수 있습니다.")
        else:
            last = state["robots"][-1]
            state["robots"].append(
                {
                    "robot_id": f"robot_{len(state['robots'])+1}",
                    "name": f"Robot_{len(state['robots'])+1}",
                    "parts": list(last["parts"]),
                    "power_budget": last["power_budget"],
                    "energy_used": 0.0,
                    "tasks_remaining": 3,
                    "state": "idle",
                    "history": [],
                }
            )
            add_log(state, "로봇을 추가했습니다.")
            st.rerun()

    for index, robot in enumerate(state["robots"]):
        st.markdown(f"#### 로봇 {index+1}: {robot['name']} "
                    f"<span style='color:#666'>(파워 예산 {robot['power_budget']:g})</span>",
                    unsafe_allow_html=True)
        col_name, col_budget = st.columns([2, 1])
        with col_name:
            new_name = st.text_input("이름", value=robot["name"], key=f"name_{index}")
            if new_name != robot["name"]:
                robot["name"] = new_name[:MAX_ROBOT_NAME_LEN]
        with col_budget:
            new_budget = st.number_input(
                "파워 예산", min_value=0.0, max_value=1000.0,
                value=float(robot["power_budget"]), step=0.5, key=f"budget_{index}",
            )
            if new_budget != robot["power_budget"]:
                robot["power_budget"] = float(new_budget)

        render_drag_assembly(state, index)

        # 요약 + 예산 경고
        st.caption(
            f"질량 {robot_mass(robot['parts']):g} | 소비전력 {robot_power_draw(robot['parts']):g} | "
            f"틱당 에너지 {energy_per_tick(robot['parts']):g} | 예산 {robot['power_budget']:g} | "
            f"남은 작업 {robot['tasks_remaining']}"
        )
        if robot_power_draw(robot["parts"]) > robot["power_budget"]:
            st.error("소비 전력이 파워 예산을 초과합니다. Run 시 error 상태가 됩니다.")

    if len(state["robots"]) > 1:
        remove_index = st.selectbox(
            "삭제할 로봇", range(len(state["robots"])),
            format_func=lambda i: state["robots"][i]["name"],
            key="remove_robot_select",
        )
        if st.button("🗑️ 선택한 로봇 삭제"):
            removed = state["robots"].pop(remove_index)
            add_log(state, f"'{removed['name']}' 삭제")
            st.rerun()

    st.divider()
    # 3) 시뮬레이션 + KPI
    st.subheader("3. 시뮬레이션 실행 / 결과")
    col_run, col_step, col_reset, col_ticks = st.columns([2, 2, 2, 1])
    ticks = col_ticks.number_input("틱", min_value=1, max_value=200, value=1, step=1)
    if col_run.button("▶ Run", width="stretch", type="primary"):
        run_simulation(state, ticks=int(ticks))
        st.rerun()
    if col_step.button("⏭ Step", width="stretch"):
        step_simulation(state)
        st.rerun()
    if col_reset.button("↺ Reset", width="stretch"):
        st.session_state["state"] = default_state()
        st.rerun()

    kpi_cards(state)
    visualize(state)

    st.divider()
    st.subheader("4. 로그 / 블루프린트 저장·불러오기")
    with st.expander("로그 보기", expanded=False):
        for line in reversed(state["log"][-50:]):
            st.write(line)

    render_blueprint_io(state)


if __name__ == "__main__":
    main()
