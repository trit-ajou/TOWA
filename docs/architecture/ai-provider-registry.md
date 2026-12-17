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

정의: `model_engine/providers/builtin.py`. 호출 코드는 `model_engine/providers/image_edit/`와 `model_engine/providers/text_chat.py`에 있다.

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

## 페이지 번역

`builtin.translation`은 레지스트리의 `text_chat.chat`에 한 페이지의 대사를 한 번에 넘긴다. 전송 방식은 프로바이더가 담당한다. 읽기 순서, 문맥 지시, 응답 검증은 모든 모델이 공유한다.

로컬에서 OpenAI 호환 서버를 사용할 때는 다음 세 변수를 셸이나 Git에서 제외된 Compose 환경 파일에 설정한다. 주소와 모델 식별자는 실행 환경에 맞게 바꾼다.

```dotenv
TOWA_TRANSLATION_PROVIDER=openai_compatible
TOWA_OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:1234/v1
TOWA_TRANSLATION_MODEL_NAME=local-model
```

컨테이너에서는 컨테이너에서 접근 가능한 주소를 사용한다. 로컬 요청이 서버 주소를 직접 지정하면 해당 요청의 모델명 또는 프로바이더 기본값을 사용한다. 로컬 호환 서버의 실제 모델명은 번역 결과와 단계 보고서에서 `local`로 표시한다.

## Codex CLI 게이트

읽기 전용 샌드박스에서도 셸 명령은 파일을 읽을 수 있다. `codex_cli`는 이미지 편집 요청마다 다음 설정으로 `codex exec`를 실행한다.

1. 사용자 설정과 실행 규칙을 무시하고 훅을 끈다(`--ignore-user-config --ignore-rules --disable hooks`).
2. `--disable shell_tool`로 명령 실행을 차단한다. `view_image`, `multi_agent`, `goals`도 각각 끄고 `web_search="disabled"`로 웹 검색을 차단한다. 입력 이미지는 `-i`로 직접 첨부한다.
3. 빈 임시 폴더에서 읽기 전용 샌드박스를 사용하고 승인 요청과 세션 저장을 끈다.
4. `--json` 이벤트의 `item`이 `agent_message`나 `reasoning` 이외의 유형이면 프로세스를 종료하고 실패로 처리한다. 이 감시는 이미 시작된 동작을 되돌릴 수 없다.

이 설정은 지정한 도구만 끈다. Codex CLI 0.171.0에서 모의 서버가 보낸 `exec_command` 호출은 실행 전에 거부됐고, 도구 목록에는 `request_user_input`이 남았다. 개인 구독으로 이미지를 편집할 때는 이미지 생성이 별도 `item`으로 나타나지 않았다. CLI를 업데이트할 때는 명령 거부와 실제 이미지 반환을 각각 확인한다.

결과 이미지는 `$CODEX_HOME/generated_images/<thread_id>/`에서 읽는다. 개인 구독을 쓰므로 SaaS에서는 선택할 수 없다.

## provider 추가

1. `providers/image_edit/` 또는 기존 translation adapter가 그 API를 부를 수 있는지 확인하고, 필요하면 호출 함수를 추가한다.
2. `providers/builtin.py`에 `ProviderSpec`을 등록한다.
3. 키 이름과 실행 모드가 정해지므로 resolver·routing·스크립트 선택지는 따로 고치지 않는다. 개인 키로 열려면 `personal_saas=True`와 UI의 `PERSONAL_PROVIDERS`를 함께 바꾼다.
