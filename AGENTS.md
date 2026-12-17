# Agent Rules

## General
- Think in English, answer in Korean.
- 매 턴 그리고 컨텍스트 압축 직후, `AGENTS.md`를 반드시 한 번 읽으세요.
- `python` 대신 `python3`를 사용하세요.
- plan 모드가 아니더라도, 명확한 수정 지시가 없으면 파일을 수정하지 말고 사용자에게 허락을 구하세요. 단, 간단한 수정은 즉시 패치해도 괜찮습니다.
- 변경이 논리적으로 완결되고 체크포인트로 남길 가치가 있으면 적극적으로 커밋하세요.
- `AGENTS.md` 수정이 필요한 경우, 직접 수정하지 말고 사용자에게 요청하세요. 단, `Docs` 세션의 문서 목록은 수정하셔도 됩니다.
- fast-forward merge 금지합니다.

## Docs
- 프로젝트 전반에 적용되는 중요한 규칙/방법론/접근법/리팩토링을 적용할 경우 `docs/` 디렉토리에 간단히 문서화하고, 그 문서에 대한 설명을 아래 목록에 작성하세요:
  - [docs/example.md](docs/example.md): 예시입니다. 이 문서는 존재하지 않습니다. *이 목록은 에이전트가 수정할 수 있습니다.*
  - [docs/contracts/http-contract.md](docs/contracts/http-contract.md): 현재 구현 기준 단일 HTTP 계약 문서입니다. `UI engine`, `service engine`, `model engine` 간 wire contract를 함께 정의합니다.
  - [docs/architecture/service-engine-boundary.md](docs/architecture/service-engine-boundary.md): `service_engine`의 책임 경계, 비목표, 고정된 v1 설계 선택을 정리합니다.
  - [docs/architecture/project-page-storage-boundary.md](docs/architecture/project-page-storage-boundary.md): cloud `project/page` 저장의 authority, page summary와 page snapshot 구분, multipart snapshot 규칙을 정리합니다.
  - [docs/architecture/ui-model-abstract-boundary.md](docs/architecture/ui-model-abstract-boundary.md): `UI engine`과 `model engine` 사이에서 이번 단계에 고정하는 추상 경계와 의도적으로 미루는 세부 wire shape를 정리합니다.
  - [docs/architecture/ui-model-implementation.md](docs/architecture/ui-model-implementation.md): 현재 저장소 기준 `UI engine <-> model engine` 실제 구현 가이드입니다. multipart create, `document_patch`, UI migration path를 설명합니다.
  - [docs/architecture/boundary-open-questions.md](docs/architecture/boundary-open-questions.md): v1 boundary를 구현하기 전에 정해야 하는 미결 질문과 합의 필요 항목을 추적합니다.
  - [docs/architecture/ai-provider-registry.md](docs/architecture/ai-provider-registry.md): AI provider를 벤더 단위로 정의하는 레지스트리, provider id 기준 키, stage별 provider 선택 순서, Codex CLI 게이트를 정리합니다.

### 계획 적용 시 문서 작성 요령
- 계획을 적용하는 턴을 시작할 때는 전체 계획을 **그대로** `임시 계획 문서`로 기록합니다.
- 컨텍스트 압축 직후, `임시 계획 문서`를 반드시 한 번 읽으세요(존재한다면).
- 계획 적용 완료 시 `임시 계획 문서`는 삭제합니다.
- 간단한 수정은 위 절차를 따르지 않고 즉시 패치해도 괜찮습니다.

### 오류 발생 시 문서 작성 요령
- 검증 중 오류나 예외가 발생했을 때 아래 절차에 따릅니다:
  1. 현재 진행 중인 task overall을 문서화하여 `임시 계획 문서`를 작성합니다. 이미 `임시 계획 문서`가 존재한다면 생략합니다.
  2. 라이브 검증, probe, 로그 분석, 코드 분석 등을 통해 원인을 파악합니다. 필요하다면 코드를 수정해도 됩니다.
  3. 해당 오류에 대해 `임시 오류 문서`를 작성합니다.
  4. 패치 전 워크플로우의 전체적인 철학과 AGENTS.md의 방향성을 먼저 파악하세요. 이를 `임시 오류 문서`에 업데이트합니다.
  5. 워크플로우의 전체적인 철학과 AGENTS.md의 방향성을 크게 해치지 않는 선에서 수정 계획을 세웁니다. 수정 계획을 `임시 오류 문서`에 업데이트합니다.
  6. 코드를 수정하고 검증합니다. 문제가 고쳐졌다면 `임시 오류 문서`는 삭제하고 `임시 계획 문서`에 따라 계속합니다. 새로운 오류나 예외가 발생할 경우 `임시 오류 문서`를 업데이트하고, 같은 절차를 통해 문제를 해결합니다.
- 컨텍스트 압축 직후, `임시 오류 문서`를 반드시 한 번 읽으세요(존재한다면).
- 간단한 수정은 위 절차를 따르지 않고 즉시 패치해도 괜찮습니다.

## Workspace
- 이 프로젝트는 만화 번역을 위한 통합 워크스테이션 with AI 개발 프로젝트입니다.
- UI engine, model engine, service engine으로 나눕니다. 작업에 앞서 현재 브랜치를 파악하세요.
- `service_engine` 브랜치에서는 각 엔진의 통신 레이어와 service engine을 담당합니다. UI engine과 model engine의 세부 구현은 건드리지 않습니다.
- `ui_engine` 브랜치에서는 UI engine의 세부 구현을 담당합니다.
- `model_engine` 브랜치에서는 model engine의 세부 구현을 담당합니다.
- 빌드와 테스트 모두 Docker를 사용합니다.

## Docs
- 프로젝트 전반에 적용되는 중요한 규칙/방법론/접근법/리팩토링을 적용할 경우 `docs/` 디렉토리에 간단히 문서화하고, 그 문서에 대한 설명을 아래 목록에 작성하세요:
  - [docs/contracts/http-contract.md](docs/contracts/http-contract.md): 현재 구현 기준 단일 HTTP 계약 문서입니다. `UI engine`, `service engine`, `model engine` 간 wire contract를 함께 정의합니다.
  - [docs/architecture/service-engine-boundary.md](docs/architecture/service-engine-boundary.md): `service_engine`의 책임 경계, 비목표, 고정된 v1 설계 선택을 정리합니다.
  - [docs/architecture/project-page-storage-boundary.md](docs/architecture/project-page-storage-boundary.md): cloud `project/page` 저장의 authority, page summary와 page snapshot 구분, multipart snapshot 규칙을 정리합니다.
  - [docs/architecture/ui-model-abstract-boundary.md](docs/architecture/ui-model-abstract-boundary.md): `UI engine`과 `model engine` 사이에서 이번 단계에 고정하는 추상 경계와 의도적으로 미루는 세부 wire shape를 정리합니다.
  - [docs/architecture/boundary-open-questions.md](docs/architecture/boundary-open-questions.md): v1 boundary를 구현하기 전에 정해야 하는 미결 질문과 합의 필요 항목을 추적합니다.
  - [docs/architecture/ai-provider-registry.md](docs/architecture/ai-provider-registry.md): AI provider를 벤더 단위로 정의하는 레지스트리, provider id 기준 키, stage별 provider 선택 순서, Codex CLI 게이트를 정리합니다.
