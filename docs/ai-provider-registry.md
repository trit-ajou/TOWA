# AI provider 레지스트리

`model_engine/providers/`는 외부 AI provider를 벤더(계정·게이트웨이) 단위로 한곳에 정의한다. stage는 provider id와 필요한 기능만 말하고, 키·엔드포인트·기본 모델은 레지스트리가 정한다.

## provider

| id | 기능 | 키 | 실행 모드 | SaaS 개인 키 |
|---|---|---|---|---|
| `gemini` | image_edit, text_chat(Gemini 방식) | API key | local, saas | 예 |
| `factchat` | image_edit, text_chat(OpenAI chat 방식) | API key | local, saas | 예 |
| `openai` | image_edit(Images edits, 마스크 지원) | API key | local, saas | 아니오 |
| `openai_compatible` | text_chat(OpenAI chat 방식, base URL 설정) | 선택 | local, saas | 아니오 |
| `codex_cli` | image_edit | 이 컴퓨터의 Codex 로그인 | local | 아니오 |

정의: `model_engine/providers/builtin.py`. 호출 코드: `model_engine/providers/image_edit/`.

## 키

키 이름은 provider id다. 같은 키가 그 provider를 쓰는 모든 stage에 쓰인다.

- 요청별 키: `runtime_context.session_provider_secrets[<provider id>]`
- 플랫폼 키: `TOWA_PLATFORM_PROVIDER_<ID>_API_KEY`
- local 실행 키: `TOWA_<ID>_API_KEY` 또는 runtime config `providers.<id>.api_key`
- `codex_cli`는 키가 없고 credential source가 `worker_identity`다.

해석 규칙(`model_engine/credentials/resolver.py`)은 `stage_config.provider`가 없는 stage에 키를 붙이지 않는다. 모르는 provider id는 바로 오류다.

## stage별 provider 선택

`model_engine/api/provider_routing.py`가 translation·inpaint stage의 provider, 모델, adapter를 정한다. 우선순위는 다음과 같다.

1. SaaS 개인 키 모드: 사용자가 고른 provider의 기본 모델
2. local: 요청 metadata `<stage>_provider`, `<stage>_model_name`, `openai_compatible_base_url`. SaaS는 이 값을 무시한다
3. 서버 설정: `TOWA_<STAGE>_PROVIDER`, `TOWA_<STAGE>_MODEL_NAME`
4. 기본값: inpaint `gemini`, translation `openai_compatible`(서버의 `TOWA_<STAGE>_MODEL_NAME`은 이 기본 provider에도 적용)

모델 이름은 같은 단계에서 고른 provider와 함께일 때만 쓴다.

## Codex CLI 게이트

Codex는 코딩 에이전트라서, 개발자의 Codex 설정이 디스크 전체 접근이나 MCP 도구를 허용하고 있을 수 있다. `codex_cli`는 이미지 생성만 쓰도록 세 겹으로 막는다.

1. 사용자 설정·규칙·훅을 읽지 않는다(`--ignore-user-config --ignore-rules --disable hooks`).
2. 읽기 전용 샌드박스, 승인 요청 없음, 빈 임시 작업 폴더, 세션 기록 없음.
3. `--json` 이벤트에서 에이전트 텍스트가 아닌 item(명령 실행 등)이 시작되면 즉시 종료하고 실패로 처리한다.

결과 이미지는 `$CODEX_HOME/generated_images/<thread_id>/`에서 읽는다. 개인 구독을 쓰므로 SaaS에서는 선택할 수 없다.

## provider 추가

1. `providers/image_edit/` 또는 기존 translation adapter가 그 API를 부를 수 있는지 확인하고, 필요하면 호출 함수를 추가한다.
2. `providers/builtin.py`에 `ProviderSpec`을 등록한다.
3. 키 이름과 실행 모드가 정해지므로 resolver·routing·스크립트 선택지는 따로 고치지 않는다. 개인 키로 열려면 `personal_saas=True`와 UI의 `PERSONAL_PROVIDERS`를 함께 바꾼다.
