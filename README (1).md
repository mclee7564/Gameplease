# 로봇 제작 시뮬레이터 (Streamlit MVP)

부품(프레임/암/그리퍼/비전/배터리)을 조합해 로봇을 구성하고, 한 틱씩 진행하며
에너지 사용량과 남은 작업 수를 확인하는 최소 실행형 Streamlit 앱입니다.
GUI(Tkinter) 없이 **웹 브라우저(Streamlit)** 에서만 동작하며, 헤드리스/컨테이너 환경에서도 실행됩니다.

## 파일 구성

| 경로 | 역할 |
| --- | --- |
| `main.py` | Streamlit 앱 진입점(부품 카탈로그/설명, 드래그·클릭 조립, Run/Step/Reset, KPI, 차트, 로그, 블루프린트 저장/불러오기) |
| `requirements.txt` | 실행에 필요한 최소 의존성 |
| `samples/sample_blueprint.json` | 예시 블루프린트(플릿 2대) |
| `.streamlit/config.toml` | 테마/서버 설정(선택) |

## 설치 및 실행

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run main.py
```

브라우저에서 http://localhost:8501 이 열립니다.

> 참고: 앱은 로컬 파일에 쓰지 않습니다. 상태는 브라우저 세션(st.session_state)에만
> 보관되므로, 브라우저를 닫으면 초기 상태로 돌아갑니다. 보관/공유는 **JSON 다운로드/업로드**를 사용하세요.

## 사용 흐름 (한 화면, 스크롤 없이)

1. **부품 카탈로그**: 부품 모양(그림)이 보이고, `설명 보기` 버튼을 누르면 그 부품의 역할/주의사항이 박스로 나옵니다.
2. **로봇 조립 (드래그/클릭)**: 로봇마다 왼쪽 **부품 팔레트**에서 부품을 누르고 오른쪽 **로봇 영역**에 올립니다.
   - 이미 있는 부품을 다시 누르면 제거됩니다. `이 로봇 초기화(부품 비우기)`로 전부 비울 수 있습니다.
   - 브라우저 드래그 앤 드롭을 네이티브로 받으려면 Streamlit 기본 위젯으로는 불가능해, "끌어오듯 누르는" 방식으로 구현했습니다(같은 조작감).
   - 부품 최대 10개, 로봇 최대 10대까지 추가할 수 있습니다.
3. **이름/파워 예산**을 로봇별로 바꿀 수 있고, 소비 전력이 예산을 넘으면 빨간 경고가 뜹니다.
4. **시뮬레이션 실행 / 결과**: `▶ Run`(틱 수만큼 반복) / `⏭ Step`(1틱) / `↺ Reset`. KPI 카드와 로봇별 차트·표로 확인합니다.
5. **로그 / 블루프린트**: 로그는 접었다 열 수 있고, `⬇️ JSON 다운로드` 후 `JSON 업로드`로 복원합니다.

> 참고: 앱은 로컬 파일에 쓰지 않습니다. 상태는 브라우저 세션에만 보관되므로 브라우저를 닫으면 초기 상태로 돌아갑니다. 보관/공유는 JSON 다운로드/업로드를 사용하세요.

## 시뮬레이션 규칙(결정론적)
- 틱당 에너지 소모: `2.0 + max(0, 부품수 - 1) * 0.5`
- 틱당 작업 수: 1 감소
- `tasks_remaining == 0` → 상태 `done`
- 소비 전력 합(`parts` 의 `power` 합) > `power_budget` → 상태 `error`
- 배터리(`capacity` 보유) 사용 시 누적 사용량이 용량 초과 → 상태 `error`
- 난수/타이밍 의존 없음(같은 입력이면 같은 결과)

### 블루프린트 JSON(스키마, v1.0)
```json
{
  "name": "blueprint 이름",
  "version": "1.0",
  "global": { "simulation_tick": 0, "log": ["..."] },
  "fleet": [
    {
      "robot_id": "robot_1",
      "name": "Alpha",
      "parts": ["frame", "arm", "gripper"],
      "power_budget": 20.0,
      "energy_used": 0.0,
      "tasks_remaining": 5,
      "state": "idle"
    }
  ]
}
```
- `fleet` 대신 단일 `robot` 객체도 허용합니다.
- 누락 필드는 기본값으로 채웁니다: `power_budget=20`, `energy_used=0`, `tasks_remaining=1`, `state="idle"`.
- 검증 실패 시 앱이 **친절한 오류 메시지**를 표시하고 상태를 변경하지 않습니다(JSON 파싱 실패, 필드 누락,
  숫자 변환 실패, 알 수 없는 부품 id, 부품 중복, 부품 수/로봇 수 초과 등).
- 보안: 업로드 크기 제한(512KB), 로봇/부품/이름 길이 제한, 로그 300건 제한, `NaN/Infinity` 거부.

## GitHub에 올리고 배포하기 (Streamlit Cloud)

1. 저장소 생성 후 파일 업로드(또는 `git`):
   ```bash
   git init
   git add .
   git commit -m "feat: robot simulator MVP"
   git branch -M main
   git remote add origin https://github.com/<USER>/<REPO>.git
   git push -u origin main
   ```
2. [share.streamlit.io](https://share.streamlit.io) 에서 GitHub 레포 연결.
3. **Main file path**: `main.py`
4. **Python version**: 3.10 이상 권장. **Requirements file**: `requirements.txt` (자동 인식)
5. Deploy 후 발급된 URL로 공유. 앱 재시작/업데이트는 GitHub push 시 자동 반영.
6. 참고: Streamlit Cloud는 로컬 파일 쓰기가 제한될 수 있으므로 이 앱은 **다운로드/업로드 중심**입니다.

### CI(선택)
`.github/workflows/ci.yml` 에 Python 설정 + `pip install -r requirements.txt` + `python -m py_compile main.py`
정도만 두면 문법/의존성 설치 검증으로 충분합니다(테스트 프레임워크는 MVP에서 생략).

## 검증 체크리스트

1. `streamlit run main.py` 실행 후 예외(빨간 에러) 없이 페이지 표시.
2. 기본 로봇: `Step` 1회 → 에너지 3.5, 남은 작업 4.
3. `Run` 을 5회(틱 수 5) → 남은 작업 0, 상태 `done`.
4. 파워 예산을 3으로 낮춘 뒤 `Run` → 상태 `error` + 로그에 사유 표시.
5. 로봇 추가(2대) 후 각각 Run → 로봇별 차트/표에 두 행 표시.
6. `⬇️ JSON 다운로드` 파일 열기 → 스키마 확인.
7. `JSON 업로드` 로 같은 파일 로드 → 이름/부품/남은 작업 복원.
8. 잘못된 JSON(`{not json`) 업로드 → `JSON 파싱 실패` 오류 표시, 앱 중단 없음.
9. 잘못된 스키마(`power_budget: "abc"`, 부품 12개 등) → 검증 실패 메시지 표시.

## 가정 / 확장 아이디어
- 가정: "에너지"는 틱당 누적 사용량이며, 배터리는 `capacity` 합으로 총 용량을 판단(로봇별 배분은 단순화).
- 확장: 배터리 잔량/로봇별 용량, 역할 분담(대기/동기화) 큐, 틱 자동 실행(타이머), 다중 시뮬레이션 비교,
  부품 스펙 확장(가속도/속도), SQLite 등 영속 저장(자체 서버 배포 시).

## 라이선스
비공개/내부용 기본. 배포 시 라이선스를 명시하세요.
