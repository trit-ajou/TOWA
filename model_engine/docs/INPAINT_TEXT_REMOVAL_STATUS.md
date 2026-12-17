# Inpaint Text Removal Status

## 현재 결론

현재 `inpaint` API job은 `text_detection -> mask_or_erase_planning -> inpaint` 3단계로 실행한다.

중요한 구분은 아래와 같다.

- provider i2i 호출에는 각 텍스트 박스 crop이나 mask를 따로 보내지 않는다.
- provider i2i 호출에는 원본 페이지 bitmap 1장을 통째로 보낸다.
- 텍스트 박스별 `inpaint_tasks`와 mask는 model-engine 내부 합성에만 사용한다.
- UI로 넘기는 최종 `inpainting_layer_bitmap`은 각 텍스트 region mask 영역만 불투명하고, 나머지는 투명한 PNG layer다.

즉 "각 텍스트 박스별로만 넘긴다"는 말은 provider 요청 기준으로는 아니다. UI에 붙는 최종 inpainting layer 기준으로는 맞다.

## 현재 요청/합성 흐름

1. `text_detection`
   - CRAFT로 페이지 전체에서 텍스트 region을 검출한다.
   - 현재 라이브 샘플 기준 region은 38개였다.

2. `mask_or_erase_planning`
   - 각 text region마다 `erase_mask` artifact와 `inpaint_tasks` entry를 만든다.
   - task 단위에는 `expanded_bbox`, `mask_artifact_ref`, `source_artifact_ref`, `target_layer_id`가 들어간다.

3. `inpaint`
   - provider(`stage_config.provider`)에는 원본 페이지 bitmap 1장만 보낸다.
   - provider에는 mask guide를 보내지 않는다.
   - provider raw output은 `provider_output_bitmap`으로 별도 보존한다.
   - UI용 `inpainting_layer_bitmap`은 provider raw output을 그대로 쓰지 않고, 내부 mask로 잘라낸 투명 layer로 만든다.

## 현재 설정

- provider: 서버 설정 `TOWA_INPAINT_PROVIDER`(기본 `gemini`), local은 요청 metadata `inpaint_provider`로도 고른다. 모델 기본값은 provider 레지스트리에 있다
- provider call mode: `full_page_single_call`
- provider reference image count: `1`
- provider mask guide: `no`
- UI composite mode: `mask_artifact`
- UI output mask dilation: `2px`
- local cleanup: `residual_only` (provider 출력에서 다시 검출된 글자 영역에만 Telea)

## 페이지별 위치 정합

원본 크기로 맞춘 모델 출력을 별도로 보관하고, 잔존 글자를 찾기 전에 원본 좌표에 맞춘다. 모델과 페이지에 따라 이동과 확대 비율이 달라지므로 변환 행렬은 매번 다시 추정한다. 글자 마스크가 없는 차이 기반 편집에는 적용하지 않는다.

- 긴 변을 최대 1600픽셀로 제한한 작업 이미지에서 글자와 바깥 4픽셀을 제외한다. 배경 무늬가 있는 패치의 정규화 상관으로 대응점을 찾고 RANSAC으로 아핀 변환을 추정한다.
- 지지점이 6개 미만이거나 한쪽에 몰리면 채택하지 않는다. 변형이 과도하거나 마스크와 주변 영역이 출력 범위를 벗어나는 경우에도 기존 출력을 유지한다. 탐색 범위와 임계값은 실험용 보수적 설정이며 모델별 최적값은 아니다.
- 원본 해상도에서 마스크 바깥 4픽셀의 평균 색상 절대 오차가 줄어야 한다. 후보 합성의 경계 밝기 차이가 원본과 보정 전 합성 양쪽보다 크면 거절한다. 이 수치는 선택에 쓰이므로 별도 정답 배경으로 복원 품질을 검증한다.
- 단계 보고서의 `registration`은 채택 시 `applied`, 미채택 시 사유를 담는다. 계산한 단계까지 대응점 수, 지지점 수, 주변 오차와 합성 경계 밝기 차이를 남긴다. 비교 지표는 잔존 글자 후처리 전 값이다.

## 왜 local cleanup을 추가했나

라이브 샘플을 직접 확인했을 때, provider raw output은 큰 말풍선 텍스트는 지웠지만 휴대폰 화면 안의 작은 글자와 일부 효과음/손글씨를 그대로 복사했다.

그래서 mask 기반 inpaint 경로에서는 provider raw output을 보존한 뒤, UI용 합성 전에 정합 판정을 마친 이미지에 CRAFT를 한 번 더 돌린다. 다시 검출된 글자 중 layer mask와 겹치는 영역만 OpenCV Telea로 채우고, 나머지 mask 안은 provider가 그린 픽셀을 그대로 쓴다.

planning mask 전체에 Telea를 쓰지 않는 이유: 합성 mask와 같은 영역을 Telea로 채우면 mask 안이 모두 mask 경계의 보간값이 되어 provider 출력이 쓰이지 않는다. 원본에 같은 mask로 Telea만 적용해도 원본 대비 SSIM이 같게 나왔다.

이 cleanup은 provider raw artifact에는 적용하지 않는다. 최종 UI layer를 만들 때만 적용한다. 지표는 `local_text_cleanup`(`residual_only`·`no_residual_text`·`disabled`), `residual_region_count`, `residual_mask_pixel_count`다.

## 왜 expanded bbox를 기본으로 쓰지 않나

`expanded_bbox`는 원본 글자를 확실히 덮는 데는 유리하지만, 휴대폰 화면처럼 텍스트 주변에 실제 그림 정보가 많은 영역까지 과하게 덮었다.

현재 기본값은 `mask_artifact + output_mask_dilate_radius=2`다. 이 방식은 텍스트 획 주변만 좁게 덮어서 "오직 글자만 지우기" 목표에 더 가깝다.

## 라이브 확인 결과

아래는 provider가 `mindlogic`(현 `factchat`)·`imagen-3.0-capability-001`이던 시점의 확인이다.

비교 이미지:

- `model_engine/.runtime/live_inpaint_visual_check_final/comparison_grid.png`

관측값:

- `text_detection.region_count = 38`
- `mask_or_erase_planning.task_count = 38`
- `inpaint.composite_mask_mode = mask_artifact`
- `inpaint.output_mask_dilate_radius = 2`
- `inpaint.local_text_cleanup = opencv_inpaint`
- `inpaint.cleanup_mask_pixel_count = 131007`
- UI final layer alpha nonzero ratio는 약 `0.089`였다.

결과 품질:

- 큰 말풍선 글자는 대부분 제거됐다.
- provider가 복사하던 작은 글자도 local cleanup 이후 대부분 제거됐다.
- 다만 복잡한 배경 위의 작은 글자 영역에는 약간의 번짐이 남는다.
- UI에 넘기는 layer는 전체 페이지가 아니라 텍스트 mask 주변만 불투명하다.

## 관련 파일

- `model_engine/api/jobs.py`
  - API `inpaint` stage wiring과 `output_mask_mode`, `output_mask_dilate_radius` 설정.
- `model_engine/builtin_models/inpaint.py`
  - provider 호출(레지스트리 경유), provider raw artifact 저장.
- `model_engine/builtin_models/inpaint_compositing.py`
  - local cleanup, 최종 transparent layer 합성.
- `model_engine/stages/mask_or_erase_planning.py`
  - text region별 `erase_mask`와 `inpaint_tasks` 생성.
- `model_engine/tests/test_job_executor.py`
  - API inpaint가 detection/planning/inpaint를 타고 masked transparent layer를 만드는지 검증.
