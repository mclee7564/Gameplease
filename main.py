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


def reset_robot(state: dict[str, Any], index: int, tick_only: bool = False) -> None:
    """로봇 1대를 초기 상태로. tick_only=True면 tick/에너지는 유지."""
    robot = state["robots"][index]
    robot["parts"] = list(DEFAULT_PARTS[index]) if tick_only else robot["parts"]
    if not tick_only:
        robot["energy_used"] = 0.0
        robot["tasks_remaining"] = robot.get("initial_tasks", 5)
        robot["state"] = "idle"
        robot["history"] = []
    add_log(state, f"{robot['name']} 리셋")


DEFAULT_PARTS = [["frame", "arm", "gripper"]]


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


def editor_for_robot(state: dict[str, Any], index: int) -> None:
    """로봇 1대 편집 UI(이름/파워 예산/부품 선택)."""
    robot = state["robots"][index]
    st.subheader(f"로봇 {index+1}: {robot['name']}")

    col1, col2 = st.columns([1, 1])
    with col1:
        new_name = st.text_input("이름", value=robot["name"], key=f"name_{index}")
        if new_name != robot["name"]:
            robot["name"] = new_name[:MAX_ROBOT_NAME_LEN]
    with col2:
        new_budget = st.number_input(
            "파워 예산",
            min_value=0.0,
            max_value=1000.0,
            value=float(robot["power_budget"]),
            step=0.5,
            key=f"budget_{index}",
        )
        if new_budget != robot["power_budget"]:
            robot["power_budget"] = float(new_budget)

    st.markdown("**부품 선택** (체크된 부품이 구성)")
    current = set(robot["parts"])
    cols = st.columns(len(CATALOG_ORDER))
    for i, pid in enumerate(CATALOG_ORDER):
        info = PARTS_CATALOG[pid]
        spec = info["specs"]
        label = f"{info['name']}\n질량 {spec['mass']:g} / 전력 {spec['power']:g}"
        if st.checkbox(label, value=pid in current, key=f"part_{index}_{pid}"):
            current.add(pid)
        else:
            current.discard(pid)

    # 필수 부품(frame) 보장
    if "frame" not in current:
        st.warning("frame 은 필수입니다. 자동으로 추가했습니다.")
        current.add("frame")
    robot["parts"] = [p for p in CATALOG_ORDER if p in current][:MAX_PARTS_PER_ROBOT]

    # 요약
    st.caption(
        f"질량 합 {robot_mass(robot['parts']):g} | "
        f"소비전력 {robot_power_draw(robot['parts']):g} | "
        f"틱당 에너지 {energy_per_tick(robot['parts']):g} | "
        f"예산 {robot['power_budget']:g} | "
        f"남은 작업 {robot['tasks_remaining']}"
    )
    if robot_power_draw(robot["parts"]) > robot["power_budget"]:
        st.error("소비 전력이 파워 예산을 초과합니다. Run 시 error 상태가 됩니다.")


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
    st.title("🤖 로봇 제작 시뮬레이터 (MVP)")
    st.caption(
        "부품을 조합해 로봇을 만들고, Run/Step으로 에너지·작업 진행을 확인합니다. "
        "상태는 브라우저 세션에만 보관됩니다."
    )

    state = ensure_state()
    render_sidebar(state)

    st.divider()
    st.subheader("1. 로봇 구성")
    # 로봇 추가/삭제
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

    # 로봇 편집
    for index, robot in enumerate(state["robots"]):
        editor_for_robot(state, index)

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
    st.subheader("2. 시뮬레이션 결과 / KPI")
    kpi_cards(state)
    visualize(state)

    st.divider()
    st.subheader("3. 로그")
    with st.expander("로그 보기", expanded=False):
        for line in reversed(state["log"][-50:]):
            st.write(line)

    st.divider()
    render_blueprint_io(state)


if __name__ == "__main__":
    main()
