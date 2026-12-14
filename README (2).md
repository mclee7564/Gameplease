# 로봇 제작 시뮬레이터 (Streamlit) — 최소 실행형

부품을 보고 → 드래그로 로봇(머리/몸통/팔/다리/배터리/모터/센서 자리)에 조립하고 → Run/Step으로
에너지·남은 작업·상태를 확인하는 앱입니다. GUI(Tkinter) 없이 웹(Streamlit)에서만 동작합니다.

## 파일 구조
```
main.py                        앱 진입점(카탈로그/드래그 조립/시뮬레이션/KPI/JSON 저장·로드)
requirements.txt               의존성(streamlit)
samples/sample_blueprint.json  예시 블루프린트(플릿 2대)
component/drag_canvas/         드래그 앤 드롭 커스텀 컴포넌트
  index.html                   화면(팔레트 → 자리로 드래그)
  *.js                         React/react-dom/Streamlit 커넥터/@dnd-kit 원본(벤더링)
  vendor-loader.js             CommonJS(@dnd-kit)를 브라우저에서 로드하는 로더
  manifest.json                파일별 바이트/sha256
  README.md                    라이브러리 출처·라이선스
```

## 설치 및 실행
```bash
pip install -r requirements.txt
streamlit run main.py
```
브라우저에서 http://localhost:8501

## 사용 흐름
1. **부품 카탈로그**: 부품(몸통/프레임, 모터, 집게팔, 손(그리퍼), 센서, 배터리)의 3D 느낌 그림과 설명.
2. **로봇 조립(드래그)**: 왼쪽 팔레트에서 부품을 끌어 오른쪽 자리(머리/몸통/왼쪽 팔/오른쪽 팔/왼쪽 다리/오른쪽 다리/배터리 자리/모터 자리/센서 자리)에 놓습니다.
   - 같은 부품을 같은 자리에 다시 놓으면 그 자리에서 빠집니다.
   - 다른 자리에 놓으면 그 자리로 이동(교체)됩니다.
   - 드래그가 안 되는 환경이면 자동으로 **클릭 대체 UI**(자리 선택 → 부품 선택 → 놓기/이 자리 비우기)로 바뀝니다.
3. **시뮬레이션**: `▶ Run`(틱 수만큼 반복) / `⏭ Step`(1틱) / `↺ Reset`. KPI(틱/총 에너지/남은 작업/완료·오류)와 표, 로그.
4. **블루프린트**: `⬇️ JSON 다운로드`, `JSON 업로드`로 저장/복원.

### 시뮬레이션 규칙(결정론적)
- 틱당 에너지 소모: `2.0 + max(0, 부품 수 - 1) * 0.5`
- 틱당 작업 1 감소, `tasks_remaining == 0` → `done`
- 누적 에너지 > 배터리 용량(100) → `error`
- 부품 소비 전력 합(프레임 0/모터 3/집게팔 7/손 5/센서 2/배터리 -1) > 파워 예산 → `error`
- 난수/타이밍 없음(같은 입력이면 같은 결과)

### 블루프린트 스키마(v1.0)
```json
{
  "name": "demo_fleet",
  "version": "1.0",
  "global": { "simulation_tick": 0, "log": ["샘플 블루프린트"] },
  "fleet": [
    {
      "robot_id": "robot_1",
      "name": "Alpha",
      "placed": { "head": "vision", "body": "frame", "arm_l": "arm", "arm_r": "arm",
                  "leg_l": "motor", "leg_r": "motor", "battery": "battery",
                  "motor": "motor", "sensor": "vision" },
      "power_budget": 40.0,
      "energy_used": 0.0,
      "tasks_remaining": 6,
      "state": "idle"
    }
  ]
}
```
- `placed`는 자리→부품 매핑입니다(자리: head/body/arm_l/arm_r/leg_l/leg_r/battery/motor/sensor).
- 누락 필드는 기본값으로 채웁니다(`power_budget=20`, `energy_used=0`, `tasks_remaining=1`, `state="idle"`).
- 잘못된 JSON/자리/부품/숫자/음수 작업 수는 친절히 오류를 표시하고 상태를 바꾸지 않습니다.

## GitHub에 올리고 배포(Streamlit Cloud)
1. 레포 생성 후 위 파일을 루트에 업로드(`main.py`, `requirements.txt`가 루트에 있어야 함).
   ```bash
   git init && git add . && git commit -m "feat: robot simulator"
   git branch -M main
   git remote add origin https://github.com/<USER>/<REPO>.git
   git push -u origin main
   ```
2. share.streamlit.io → 레포/브랜치(`main`) 선택 → **Main file path**: `main.py` → Deploy.
3. push할 때마다 자동 반영됩니다. (컴포넌트 폴더 `component/drag_canvas`도 레포에 포함해야 드래그 조립이 동작합니다.)
4. 로컬 파일 쓰기를 하지 않으므로 클라우드 제약이 없습니다(저장/복원 JSON 다운로드/업로드 중심).

## 검증 체크리스트
1. `streamlit run main.py` 실행 후 예외 없이 표시.
2. 기본 로봇 1대: `Step` 1회 → 에너지 6(부품 9개 규칙), 남은 작업 5.
3. `Run` 6틱 → 남은 작업 0, 상태 `done`.
4. 파워 예산을 20으로 낮추고 `Step` → 상태 `error` + 로그(`소비전력 26 > 예산 20`).
5. 로봇 추가 후 KPI "남은 작업" 합계 증가.
6. `⬇️ JSON 다운로드` → `JSON 업로드` 복원.
7. 잘못된 JSON 업로드 → `JSON 파싱 실패` 오류, 앱은 계속 동작.

## 주의 / 확장
- `component/drag_canvas`의 @dnd-kit 파일은 CommonJS 빌드입니다. `vendor-loader.js`가 `require`를 최소 구현해 로드하도록 했지만,
  환경에 따라 드래그 판이 뜨지 않으면 자동으로 클릭 대체 UI가 표시됩니다. (브라우저에서 직접 확인이 필요하면 이 폴더를 정적 서버로 열어 확인하세요.)
- 사진(모터/배터리/회로기판/로봇 3D)은 이 앱이 외형까지 반영하지는 않습니다. 필요 시 부품 그림(SVG) 교체로 반영합니다.
- 확장: 부품별 정확도/속도 수치, 로봇별 배터리 잔량, 역할 분담(대기/동기화), 자동 실행 타이머.
