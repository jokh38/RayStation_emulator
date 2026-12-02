# RayStation 스크립트 개발 환경

[English](README.md) | **한국어**

RayStation(RS) Python 스크립트를 임상 RS에서 실행하기 전에 내 컴퓨터에서 작성하고, 점검하고, 테스트하기 위한 저장소입니다. 구성은 다음과 같습니다.

- **`rs_emulator`**: RS 스크립팅 API를 상태(state)까지 흉내 내는 오프라인 에뮬레이터. 스크립트는 평소의 `from connect import ...` 를 그대로 쓰고, 합성(synthetic) 환자·플랜·빔·ROI·선량 위에서 실행됩니다.
- **관측된 API 계약(contract)**: 실제 RS 설치본에서 수집한, RS가 실제로 노출한 메서드와 속성. 스크립트가 하는 모든 호출을 이것으로 점검합니다.
- **RS 프로브와 API 익스포터**: RS 안에서(테스트 환자로) 실행해 API 메타데이터를 모으고, 에뮬레이터가 추측할 수밖에 없는 동작을 확인하는 스크립트.
- 이 환경으로 개발한 **임상 스크립트**: 단종(deprecated) 장비 변환.

개발은 `.python-version`에 고정된 CPython 3.8.20 하나의 uv `.venv`에서 합니다. RS의 CPython 3.8 스크립팅 환경과 맞춘 것입니다.

---

## 목차

1. [저장소 구성](#저장소-구성)
2. [필요 사항](#필요-사항)
3. [설치와 빠른 시작](#설치와-빠른-시작)
4. [에뮬레이터에서 스크립트 실행](#에뮬레이터에서-스크립트-실행)
5. [에뮬레이터가 지원하는 범위](#에뮬레이터가-지원하는-범위)
6. [RS에서 실행하기 전 스크립트 점검](#rs에서-실행하기-전-스크립트-점검)
7. [임상 스크립트](#임상-스크립트)
8. [RS에서 API 정보 수집](#rs에서-api-정보-수집)
9. [테스트와 린트](#테스트와-린트)
10. [환자 데이터와 로컬 폴더](#환자-데이터와-로컬-폴더)
11. [문서](#문서)

---

## 저장소 구성

| 경로 | 내용 |
| --- | --- |
| `src/rs_emulator/` | 에뮬레이터 패키지와 `rs-emulator` 명령 |
| `src/rs_emulator/data/` | `contracts.json`(관측된 API 계약), `v2025_hints.json`(RS v2025 타입 API에서 얻은 인자 힌트) |
| `scripts/` | 임상 RS 스크립트. 각각 RS에서 그대로 실행되는 단일 파일 |
| `tools/` | 로컬 빌드·점검 도구, 그리고 RS 안에서 실행하는 프로브와 익스포터 |
| `tests/` | 에뮬레이터·도구·임상 스크립트의 unittest |
| `fixtures/` | 합성(`synthetic/`) 및 RS 관측 기반(`observed/`) 세션 픽스처 |
| `examples/` | 에뮬레이터용 예제 스크립트 |
| `references/public_raystation/` | 호환성 사례로 쓰는 MIT 라이선스 공개 RS 스크립트 |
| `docs/` | 사용 안내서, 계획, 카탈로그. `docs/core/`에는 프로젝트 목표와 구조 |
| `corpus/`, `rs_api/`, `local/`, `runs/` | 로컬 전용, Git에서 제외 ([환자 데이터와 로컬 폴더](#환자-데이터와-로컬-폴더) 참고) |

## 필요 사항

- [uv](https://docs.astral.sh/uv/)와 CPython 3.8.20. 이 프로젝트는 인터프리터 자동 다운로드를 막아 두었습니다(`python-downloads = "never"`). 3.8.20이 없다면 프로젝트 밖의 디렉터리에서 한 번 설치하세요: `uv python install 3.8.20`.
- numpy 1.19.5. RS 2023B 스크립트 Python에 들어 있는 버전이며 `uv sync`가 설치합니다.
- Linux만 해당: 아래 Tk 우회에 쓰는 C 컴파일러(`cc`), 데스크톱 없이 Tk 창 테스트를 돌릴 `xvfb-run`.

## 설치와 빠른 시작

```bash
uv venv --python cpython@3.8.20
uv sync --locked
uv run python --version                      # Python 3.8.20

uv run rs-emulator run examples/inspect_dose.py
uv run rs-emulator run examples/create_plan.py
uv run rs-emulator api BeamSet               # 한 타입의 계약과 구현 상태

uv run python -m unittest discover -s tests -v
xvfb-run -a uv run python -m unittest discover -s tests   # 데스크톱 없이 Tk 창 테스트까지 실행
```

**Linux의 Tk.** uv가 제공하는 Linux용 Python 3.8에는 오래된 libX11이 들어 있어서, 커서를 가진 첫 위젯에서 Tk가 비정상 종료됩니다(python-build-standalone issue 146, 고쳐진 3.8 빌드는 없음). `rs_emulator.tk_support.prepare_tk()`가 빈 `libXcursor.so.1`을 먼저 로드해 이를 피하며, 여기에 `cc`가 필요합니다. 에뮬레이터 러너와 창 테스트는 이 함수를 호출합니다. 다른 로컬 Tk 코드에서는 `tkinter.Tk()` 전에 직접 호출하세요. Windows의 RS 자체는 영향이 없습니다.

## 에뮬레이터에서 스크립트 실행

RS import를 바꾸지 않고 내 스크립트를 실행합니다.

```bash
uv run rs-emulator run path/to/script.py --fixture fixtures/synthetic/small_case.json
uv run rs-emulator run my_script.py -- --my-script-option value    # -- 뒤의 인자는 스크립트로 전달
```

| 옵션 | 의미 |
| --- | --- |
| `--fixture <json>` | 시작할 세션 데이터 (기본: 내장 합성 세션) |
| `--output <dir>` | 새 실행 디렉터리. 이미 있으면 안 됨 (기본: 새 `runs/<timestamp>/`) |
| `--modern-import` | 임시 `raystation` import 대체 모듈도 제공 |
| `--timeout <s>` | 이 시간(초)이 지나면 스크립트 중단 (기본 30) |

실행할 때마다 새 프로세스와 새 합성 세션으로 시작하고, 실행 디렉터리에 `stdout.log`, `stderr.log`, `report.json`(API 추적과 상태 요약)을 씁니다. `connect`는 스크립트가 실행되는 동안에만 존재합니다. 패키지는 최상위 `connect.py`를 설치하지 않으며, 이미 로드된 실제 `connect` 모듈을 세션이 덮어쓰지 않습니다.

테스트 코드에서 에뮬레이터를 쓰는 예:

```python
from rs_emulator import Session

session = Session.synthetic()
with session.activate():
    from connect import get_current

    beam_set = get_current("BeamSet")
    result = beam_set.FractionDose.GetDoseStatistic(RoiName="Target", DoseType="Average")
    assert result == 200.0

assert session.trace[-1]["status"] == "ok"
```

픽스처:
- `fixtures/synthetic/small_case.json`: 기본 양성자 증례
- `fixtures/synthetic/photon_static.json`: 정적 광자 플랜
- `fixtures/observed/g1_ls_4dct.json`: 장비 설정이 RS에서 관측된 값을 따르는 합성 환자. 단종된 G1_LS 버전의 플랜, 오래된 변환표를 쓰는 계획 CT, 00..90 위상의 4DCT 그룹을 담고 있습니다([README](fixtures/observed/README.md)).

예제:
- `examples/inspect_dose.py`, `examples/create_plan.py`
- `examples/unsupported_calculation.py`: 에뮬레이터가 실행하지 않는 계산을 부르면 어떤 오류가 나는지 보여 줍니다.

픽스처 설정, 수치 규약, 추적 형식, 동작 추가 방법은 [에뮬레이터 안내서](docs/EMULATOR.md)를 보세요.

## 에뮬레이터가 지원하는 범위

- **계약:** 154개 타입, 메서드 계약 595개, 속성 계약 1179개. 처음 수집한 19개 타입에, 2026-11-27 G1_LS·G2 증례의 프로브 센서스로 135개 타입이 더해졌습니다. 관측된 일부이며 RS API 전체가 아닙니다.
- **실행 가능한 핸들러:** 595개 메서드 중 62개(현재 목록은 `uv run rs-emulator api`). 컨텍스트(`get_current`), 컬렉션, 기본적인 플랜·빔셋·빔·ROI·POI 조작, 선량 조회, 일부 편집을 다룹니다.
- **나머지는 분명하게 실패합니다:**
  - 알려졌지만 구현되지 않은 호출은 `NotImplementedError`의 하위 클래스인 `UnsupportedAPIError`를 냅니다.
  - 없는 멤버, 모르는 키워드, 읽기 전용 멤버에 쓰기는 오류를 냅니다. 관측된 경우에는 RS의 메시지를 그대로 씁니다(`Object has no member ...`, `Member ... cannot be mutated directly.`).
  - 선량 계산, 최적화, 변형 정합, 외부 서비스의 결과를 성공한 것처럼 꾸며내지 않습니다.
- **출처:** 계약은 RS의 CPython 3.8.7에서 수집했고, 에뮬레이터는 CPython 3.8.20에서 실행됩니다. 마이너 버전은 같지만 패치 버전과 운영체제가 다릅니다. RS API 전체, 구형 IronPython, 수치, Windows UI 호환성은 보장하지 않습니다. 로컬 테스트 통과가 RS에서의 검증을 대신하지 않습니다.

동작을 추가하는 순서:
1. `src/rs_emulator/model.py`의 해당 모델 클래스에 `_api_<메서드이름>` 핸들러를 추가합니다. 이 이름은 계약에 있어야 합니다.
2. 픽스처 데이터와 테스트를 추가합니다.

그러면 `rs-emulator api`가 그 메서드를 구현됨으로 표시합니다.

## RS에서 실행하기 전 스크립트 점검

```bash
uv run python tools/rs_api_access.py audit scripts/rs_machine_override.py
uv run python tools/rs_api_access.py members      # 속성 접근 표
```

`audit`는 스크립트가 값을 넣는 모든 속성과 모든 API 호출을 나열합니다.
- `!!`: RS가 설정을 거부하는 속성
- `??`: 도움말에 없는 키워드, 또는 RS가 거부한 인자 조합

멤버에 값을 넣거나 새 인자를 넘기는 스크립트를 RS에서 실행하기 전에는 `!!`를 모두 해결하고 `??`를 모두 읽어 보세요. `audit`가 읽는 `rs_api/observed_access.json`은 아래의 `tools/probe_rs_setters.py`로 만듭니다. RS에서 새로 관측한 사실은 해당 도구의 `OBSERVED`/`OBSERVED_CALLS`에 기록합니다.

`tools/audit_public_script.py`는 스크립트를 import하거나 실행하지 않고 속성 호출 목록을 만듭니다. 분류용 도구이며 타입 검사기가 아닙니다.

## 임상 스크립트

모든 스크립트가 RS 안에서 실행되는 단일 파일이고, 각자 창을 띄웁니다. 입력, 출력, 규칙은 각 모듈 docstring에 자세히 적혀 있습니다. 에뮬레이터는 선량 계산, 변형 정합, 선량 매핑, DICOM 내보내기를 실행하지 못하므로, 테스트는 그 호출을 둘러싼 로직을 확인합니다. RS 단계 자체는 RS에서 확인했습니다.

### 단종 장비 변환: `scripts/rs_machine_override.py`

열려 있는 환자에서, 단종된 장비 버전의 플랜을 최신 커미셔닝 버전으로 변환합니다.

- 플랜과 빔셋별 대상 장비를 고르고 *Convert this plan*을 누르면 `<Plan>-<YYMMDD>`(오늘 날짜, 예: `1st-lung-261125`)를 만들고 원래 플랜은 그대로 둡니다.
- RS 스크립트로는 빔의 장비를 바꾸거나 장비 버전이 다른 빔을 복사할 수 없어서, 모든 빔을 레이어 단위로 다시 만듭니다.
  - 장비가 지원하면 콜리메이터 각도를 유지합니다.
  - 레인지 시프터와 스나우트는 장비에 맞춥니다.
  - 라인 세그먼트에 RaySearch의 길이 조정을 적용합니다.
  - RS가 원래 플랜의 레이어 가중치를 저장하도록 가중치를 보냅니다.
- 복사본은 MU, 레이어, 스팟 가중치를 원본과 비교합니다. 모든 복사본이 일치할 때만 환자를 저장합니다. 블록이나 MLC가 있는 빔은 거부합니다.
- 단종 빔셋의 대상 장비는 처음에 장비 유형의 기본값(`G1` → `G1_LS`, `G2` → `G2`, `DEFAULT_MACHINES`)으로 잡힙니다. 플랜 옆의 *Machine* 드롭다운으로 모든 대상을 한 번에 바꿀 수 있습니다.
- 계획 CT가 오래된 CT-밀도 변환표를 쓰면(커미셔닝에서 빠진 영상 장치이거나 이전 버전) *CT conversion table*이 현재 변환표(`OCT3`, `DEFAULT_CT_TABLE`)를 제안합니다. 이때 CT를 복사합니다. 환자를 먼저 저장하고, CT를 DICOM으로 내보내 pydicom으로 새 UID를 붙인 뒤, ROI 형상과 함께 다시 가져옵니다. 새 플랜은 그 복사본 위에 만듭니다.
- *Compute the final dose*가 켜져 있으면(기본) 복사본 확인 후 새 빔셋마다 원본 선량 격자 복셀 크기로 IonMonteCarlo 최종 선량을 계산합니다.
- 상태 표시줄과 진행 막대가 만들고 있는 빔과 레이어를 보여 줍니다. 변환에 성공하면 결과 메시지를 닫을 때 스크립트가 끝납니다.

## RS에서 API 정보 수집

아래 도구는 RS 안에서 **테스트 환자**로 실행합니다. 따로 적지 않았으면 읽기 전용이며, 끝나면 환자를 저장하지 말고 닫으세요.

| 도구 | 용도 |
| --- | --- |
| `tools/export_rs_api.py` | 계획·선량 메서드를 호출하지 않고 RS API 메타데이터를 내보냅니다. 표준 라이브러리만 씁니다. RS에서 선택해 출력 폴더를 고르거나, RS 콘솔에서 `main([...])`을 실행합니다. [RS 내보내기 안내](docs/API_EXPORT.md) 참고 |
| `tools/probe_raystation.py` | 스크립트 하나, 결과 파일 하나 `rs_probe_<date>_<time>.json` (아래 설명) |
| `tools/probe_rs_setters.py` | 스크립트로 설정할 수 있는 속성을 확인합니다. 결과 `.json`을 `audit`용 `rs_api/observed_access.json`으로 복사합니다 |
| `tools/probe_ambiguous.py` | 에뮬레이터가 아직 추측하는 부분(없는 멤버의 예외, 처방 목록 이름 등)을 확인합니다 |
| `tools/probe_layer_copy.py` | 변환된 플랜을 원본과 레이어 단위로 비교합니다 |
| `tools/probe_batch_failures.py` | 단종 장비의 빔셋을 선택한 상태에서, 커미셔닝된 이온 장비별 레인지 시프터·스나우트·스팟 튠, 빔이 쓰는 값, `CreatePBSIonBeam` 도움말을 보고합니다 |
| `tools/probe_line_weights.py` | 4DDD 위상 플랜에서 ComputeDose가 "line weights are outside machine limits"로 거부하는 원인인 라인 가중치 한계를 확인합니다 |
| `tools/probe_phase_rebuild.py` | 빈틈에 채움 스팟을 넣어 위상 빔셋을 다시 만들면 ComputeDose를 통과하는지, 선량이 얼마나 달라지는지 확인합니다 |
| `tools/probe_mc_uncertainty.py` | 다시 만든 위상 빔셋에 원본의 Monte Carlo 설정(통계 불확도)을 스크립트로 넣어 ComputeDose가 받아들이는지 확인합니다 |

**`probe_raystation.py`**는 PBS 플랜을 선택한 상태에서 실행합니다. `VALIDATE`가 없으면 아무것도 설정·호출·저장하지 않습니다. 결과는 아래 섹션들로 기록하며, 섹션이 끝날 때마다 파일을 쓰므로 RS가 실행을 끊어도 그때까지 읽은 내용은 남습니다.
- **objects**: 객체별 도움말과 `dir()` 이름, 한 번씩 읽은 계약 속성(환자 정보와 자유 텍스트 값은 가림), 호출하지 않고 조회만 한 명령(도움말 인자와 `Returns:`, Python 시그니처, 가능하면 .NET 리플렉션 시그니처)
- **devices**: 케이스 플랜의 모든 빔과 그 `RangeShifterId`, 첫 레이어의 `LeafPositions`
- **bridge**: RS 스크립팅 서비스가 알려 주는 객체별 멤버와 접근 방식(`GetMembers`), 그리고 그것이 도움말과 다른 곳
- **hints**: 브리지 어셈블리의 .NET 리플렉션, 파일 버전(RS 빌드), 문서 파일, 설치 폴더의 파일 이름과 설치된 Python 패키지
- **sources**: `connect` 소스와 설치된 `raystation.v2025` 패키지
- **census**: 루트와 케이스 장비에서 닿을 수 있는 모든 객체 타입. `MAX_CENSUS_OBJECTS`/`MAX_CENSUS_SECONDS`로 제한합니다. 실제로 있는 데이터만 만나므로, 가능한 한 다양한 데이터가 있는 테스트 케이스를 여세요.

`VALIDATE = True`로 두면 각 명령을 지어낸 키워드 하나로 호출해 RS의 인자 검사 응답을 받습니다. 실제로 실행되는 첫 호출에서 멈추고, 저장·내보내기·가져오기·불러오기·닫기는 호출하지 않습니다. `tools/export_rs_api.py --from-probe <file> --output <dir>`는 프로브 결과를 일반 API 내보내기 형식으로 바꿔 주므로 익스포터를 RS에서 따로 실행하지 않아도 됩니다.

로컬 수집 자료로 **계약 다시 만들기**:

```bash
uv run python tools/build_rs_contracts.py rs_api/api_catalog.json \
    --census rs_api/probes/rs_probe_20261127_185808.json rs_api/probes/rs_probe_20261127_190437.json
uv run python tools/build_v2025_hints.py rs_api/probes/rs_probe_20261127_190437.json
```

`build_v2025_hints.py`는 인자 이름이 RS v2025 타입 API와 맞는 계약 명령마다, v2025가 요구하는 인자와 그 타입을 기록합니다. 다른 RS 버전의 정보이므로 `rs-emulator api`와 `audit`에 표시만 하고 강제하지는 않습니다.

## 테스트와 린트

```bash
uv run python -m unittest discover -s tests                    # 테스트 133개
xvfb-run -a uv run python -m unittest discover -s tests       # Tk 창 테스트 포함 (Linux)
uv run --with ruff ruff check src tools tests scripts         # 줄 길이 120, pyproject.toml에 설정
```

`pyproject.toml`은 UP031(RS 스크립트는 RS에서 검증된 그대로 %-포맷을 씀)과 BLE001(RS 호출은 종류를 알 수 없는 .NET 예외를 던지므로 일부러 넓게 잡음)도 제외합니다.

## 환자 데이터와 로컬 폴더

환자 데이터는 절대 Git에 넣지 않습니다. 아래 폴더는 로컬 전용이며 Git에서 제외됩니다.

| 폴더 | 내용 |
| --- | --- |
| `rs_api/` | RS API 원본 수집 자료(도움말 머리말에 환자 표시가 들어갈 수 있음). 프로브 결과와 RS 로그는 `rs_api/probes/` |
| `corpus/` | 원래의 로컬 임상 스크립트, DICOM, 데이터. `corpus/local_scripts/`에는 참고용 동료 스크립트와 RaySearch 스크립트(공개하지 않음) |
| `local/` | 환자 목록 등 실행 입력 |
| `runs/` | 에뮬레이터 실행 결과 |

`*.dcm` 파일과 `.env` 파일은 어디에 있든 제외됩니다. Git에 들어가는 `contracts.json`에는 이름, 인자 목록, 접근 정보, 출처 해시만 있고, 원본 도움말, 환자 표시나 값, 내부 객체 ID, 추측한 반환 타입은 없습니다.

## 문서

- [에뮬레이터 안내서](docs/EMULATOR.md): 설치, 모듈 사용, 픽스처, 러너, 규약, 테스트
- [RS 내보내기 안내](docs/API_EXPORT.md): 메타데이터 수집과 범위의 한계
- [구현 계획](docs/EMULATOR_PLAN.md): 요구 사항과 장기 로드맵
- [공개 스크립트 카탈로그](docs/PUBLIC_SCRIPT_CATALOG.md), [기계 판독용 색인](docs/public_script_catalog.json), [MIT 참고 코드](references/public_raystation/README.md)
- [`docs/core/`](docs/core/)의 프로젝트 문서: [목표](docs/core/goal.md), [구조](docs/core/architecture.md)

## 라이선스

[MIT](LICENSE). `references/public_raystation/`의 스크립트는 각자의 MIT 고지와 저작권자를 유지합니다.

## 고지

이 저장소는 독립적인 개발 보조 도구이며 RaySearch Laboratories와 관련이 없고 그 승인이나 지원을 받지 않습니다. RayStation은 RaySearch Laboratories AB의 상표입니다. RaySearch 소프트웨어는 포함되어 있지 않습니다. `contracts.json`과 `v2025_hints.json`에는 설치된 RayStation에서 관측한 멤버 이름, 인자 이름, 접근 정보, 타입 힌트만 있고, `references/public_raystation/`의 파일은 각자의 고지를 가진 제3자 MIT 라이선스 스크립트입니다.

에뮬레이터는 치료 계획 시스템이 아니며 합성 선량은 물리 계산이 아닙니다. 로컬 테스트 통과는 임상 검증이 아닙니다. `scripts/`의 임상 스크립트는 한 기관의 RayStation 2023B와 양성자 장비용으로 작성되었습니다(장비 이름, range shifter, snout, 한계값은 그 기관의 것). 사용하려면 자신의 RayStation에서 테스트 환자로 먼저 검증하십시오. 이 저장소에는 환자 데이터가 없으며 모든 픽스처와 테스트 환자는 합성입니다. 일부 주석이 가리키는 내부 설계·사고 기록(`decision.md`, `failure.md`)과 로컬 `corpus/`는 공개하지 않습니다.

문서는 영어가 기준입니다. 내용이 다르면 [README.md](README.md)를 따르세요.
