import { computed, ref } from 'vue'
import { useStore } from 'vuex'
import { useQueryClient } from '@tanstack/vue-query'
import { useAppBackend } from '@/composables/useAppBackend'
import { useAutoSave } from '@/composables/useAutoSave'
import { useFileAdapter } from '@/composables/useFileAdapter'
import { useErrorDialog } from '@/composables/useErrorDialog'
import { useCanvasNotice } from '@/composables/useCanvasNotice'
import { getOriginalImage } from '@/composables/usePageLoader'
import { queryKeys } from '@/composables/queryKeys'
import { DEPLOYMENT_MODE } from '@/config/deployment'
import { BackendError } from '@/backend/errors'
import type { AiJobCreateInput, AiJobSnapshot, AiOperationKind } from '@/backend/contracts'
import type { Page, PageStatus } from '@/types/page'
import type { PageSummary } from '@/file-adapter'
import { runPagePipeline } from '@/ai/page-pipeline'
import { applyAiJobSnapshotToCurrentPage } from '@/ai/result-applier'
import { PERSONAL_PROVIDERS, jobCredentialContext, loadAiCredentials, type JobCredentialContext } from '@/ai/ai-credentials'
import { getTextMeta, isTextLayer } from '@/utils/text-layer'
import type { Layer } from '@bitmappery/definitions/document'

export interface AiActionResult {
  op: string
  status: string
  jobId: string
}

// AI 진행 상태는 module-scope singleton. 여러 컴포넌트(toolbox + 진행 알림 오버레이)가
// 같은 상태를 구독해야 하므로 useAiActions() 호출마다 새 ref를 만들면 안 됨.
const loading = ref<AiOperationKind | null>(null)
// AiProgressOverlay가 spinner 옆에 "N페이지 ... 중" 형태로 활성 페이지를 표시할 수
// 있도록 노출. background path에서 사용자가 페이지를 이동한 뒤에도 어디서 시작된
// 작업인지 추적된다.
const activePageIndex = ref<number | null>(null)
const lastResult = ref<AiActionResult | null>(null)

export function useAiActions() {
  const store = useStore()
  const backend = useAppBackend()
  const qc = useQueryClient()
  const fileAdapter = useFileAdapter()
  const { markDirty, saveImmediately } = useAutoSave()
  const { showError } = useErrorDialog()
  const { showNotice } = useCanvasNotice()

  function patchPageInCache(proj: string, pageId: string, patch: Partial<PageSummary>) {
    qc.setQueryData<PageSummary[]>(queryKeys.pages.byProject(proj), (old) => {
      if (!old) return old
      return old.map((p) => (p.id === pageId ? { ...p, ...patch } : p))
    })
  }

  const projectId = computed(() => store.getters['editor/currentProjectId'] as string | null)
  const selectedPageId = computed(() => store.getters['editor/selectedPageId'] as string | null)

  async function buildInput(operationKind: AiOperationKind): Promise<AiJobCreateInput> {
    const proj = projectId.value ?? 'no-project'
    const page = selectedPageId.value ?? 'no-page'
    const attempt = Date.now()
    const mode = DEPLOYMENT_MODE.value === 'cloud' ? 'saas' : 'local'
    const activeDocument = store.getters['bmp/activeDocument']
    if (!activeDocument) {
      throw new Error('No active Bitmappery document is loaded')
    }
    // AI 입력은 항상 원본(편집 전) 페이지 이미지. doc 합성(createSyncSnapshot)을
    // 보내면 누적된 텍스트/inpaint 레이어가 함께 그려져서 text_detection/OCR이
    // 노이즈가 큰 이미지를 분석하게 되고, detect와 translate 사이 OCR 품질이
    // 명백히 달라진다. 부분 inpaint(AI 지우개) 같이 "현재 편집 상태"를 입력으로
    // 받아야 하는 도구는 별도 스콥에서 추가한다.
    const primaryBitmap = await getOriginalImage(page, fileAdapter)
    if (!primaryBitmap) {
      throw new Error(`Original image not available for page ${page}`)
    }
    const requestedBy = currentUserEmail() ?? 'ui-engine'
    const textLayers: Layer[] = (activeDocument.layers ?? []).filter(isTextLayer)
    return {
      schemaVersion: 'v1',
      idempotencyKey: `project:${proj}:page:${page}:op:${operationKind}:v:${attempt}`,
      operationKind,
      requestRef: `project/${proj}/page/${page}`,
      document: {
        id: `doc_${page}`,
        name: `page-${page}`,
        width: activeDocument.width,
        height: activeDocument.height,
        layers: [
          {
            id: 'layer_primary_bitmap',
            name: 'Visible page bitmap',
            type: 'graphic',
            left: 0,
            top: 0,
            width: activeDocument.width,
            height: activeDocument.height,
            source_ref: 'artifact://input/primary_bitmap',
          },
        ],
        text_blocks: textLayers.map((layer) => {
          const meta = getTextMeta(layer)
          // detect 응답에서 받은 polygon/reading_order/writing_mode/source_region_ref는
          // 그대로 다시 model-engine에 돌려주어야 translate stage가 동일 컨텍스트로
          // 번역만 수행하고 geometry/메타를 임의로 갈아치우지 않는다.
          // (TRANSLATE_REST_CONTRACT — translate는 OCR/검출 재실행 안 함.)
          const block: Record<string, unknown> = {
            block_id: meta?.blockId ?? layer.id,
            source_lang_text: meta?.original ?? '',
            translated_text: layer.text.value,
            bbox: { x: layer.left, y: layer.top, width: layer.width, height: layer.height },
          }
          if (meta?.polygon) block.polygon = meta.polygon
          if (meta?.readingOrder !== undefined) block.reading_order = meta.readingOrder
          if (meta?.writingMode) block.writing_mode = meta.writingMode
          if (meta?.sourceRegionRef) block.source_region_ref = meta.sourceRegionRef
          return block
        }),
        stage_meta: {},
      },
      primaryBitmap,
      runtimeContext: {
        mode,
        workspace_uri: `workspace://project/${proj}/page/${page}`,
        requested_by: requestedBy,
        target_regions: [],
        selected_layer_ids: [],
        // Cloud (platform key, credits) or personal key — see src/ai/ai-credentials.ts.
        ...credentialRuntimeContext(),
      },
    }
  }

  function credentialRuntimeContext(): JobCredentialContext {
    if (DEPLOYMENT_MODE.value !== 'cloud') return {}
    const settings = loadAiCredentials(store.state.auth.user?.id)
    // Personal mode without a key still sends the mode: detection needs no
    // provider key and must not be billed to the platform.
    return jobCredentialContext(settings)
      ?? { metadata: { credential_mode: 'personal', personal_provider: settings.provider } }
  }

  /** Why this AI action can't be sent with the current settings, or null. */
  function credentialProblem(action: AiOperationKind): string | null {
    if (DEPLOYMENT_MODE.value !== 'cloud') return null
    const settings = loadAiCredentials(store.state.auth.user?.id)
    if (settings.mode === 'cloud') {
      const access = (store.state as { auth?: { cloudAccess?: { granted: boolean } } }).auth?.cloudAccess
      return access && !access.granted
        ? '클라우드(서비스 키)를 쓰려면 클라우드 비밀번호가 필요합니다. 환경설정 → 모델에서 비밀번호를 입력하거나 개인 키를 등록하세요.'
        : null
    }
    if (action === 'detect' || jobCredentialContext(settings)) return null
    const label = PERSONAL_PROVIDERS.find((p) => p.id === settings.provider)?.label ?? settings.provider
    return `${label} 개인 키가 등록되지 않았습니다. 환경설정 → 모델에서 키를 등록하세요.`
  }

  async function pollUntilTerminal(jobId: string, sessionKey: string | null): Promise<AiJobSnapshot> {
    const opts = sessionKey ? { sessionKey } : undefined
    // ~10 min. A job that finishes after the client gives up is never applied,
    // so keep generous headroom over the normal 10-60s (a first job after a
    // model-engine restart under CPU contention once took ~5 min).
    for (let i = 0; i < 600; i++) {
      const snap = await backend.aiJobs.getJob(jobId, opts)
      if (snap.status === 'succeeded' || snap.status === 'failed' || snap.status === 'partial') {
        return snap
      }
      await new Promise((r) => setTimeout(r, 1000))
    }
    throw new Error(`polling timed out for job ${jobId}`)
  }

  async function runAction(action: AiOperationKind) {
    if (loading.value !== null) return
    const problem = credentialProblem(action)
    if (problem) {
      showError('AI 사용 설정 필요', problem)
      return
    }
    loading.value = action
    lastResult.value = null
    let previousPage: Page | null = null
    let restorePreviousPage = false
    try {
      const proj = requireProjectId()
      const pageId = requirePageId()
      const pageRecord = requireCurrentPage(proj, pageId)
      previousPage = { ...pageRecord }
      patchPageInCache(proj, pageId, { status: 'ai-processing' satisfies PageStatus })
      restorePreviousPage = true

      // Expose the originating page index so AiProgressOverlay can label its
      // spinner with "N페이지 ...중" — important on the background path where
      // the user may have moved on to a different page.
      activePageIndex.value = pageRecord.index

      const input = await buildInput(action)
      const sessionKey = (store.state as { auth?: { sessionKey: string | null } }).auth?.sessionKey ?? null
      const opts = sessionKey ? { sessionKey } : undefined
      const submit = async (job: AiJobCreateInput) => {
        const created = await backend.aiJobs.createJob(job, opts)
        return pollUntilTerminal(created.jobId, sessionKey)
      }
      const final = action === 'pipeline' ? await runPagePipeline(input, submit) : await submit(input)
      if (final.status === 'succeeded') {
        const applied = await applyAiJobSnapshotToCurrentPage({
          store,
          queryClient: qc,
          backend: backend.aiJobs,
          fileAdapter,
          snapshot: final,
          primaryBitmap: input.primaryBitmap,
          projectId: proj,
          pageId,
          markDirty,
          saveImmediately,
          onBackgroundApplied: (index) => {
            showNotice(`${index}페이지 AI ${aiActionLabel(action)} 완료`)
          },
          sessionKey,
        })
        restorePreviousPage = false
        lastResult.value = {
          op: action,
          status: `${final.status}: +${applied.textLayerCount} text, +${applied.graphicLayerCount} image`,
          jobId: final.jobId,
        }
      } else {
        restorePage(previousPage)
        restorePreviousPage = false
        const reason = final.error?.message ? `: ${final.error.message}` : ''
        lastResult.value = { op: action, status: `${final.status}${reason}`, jobId: final.jobId }
        // 실패/부분 성공도 사용자가 진행 상황을 알 수 있게 dismissible 다이얼로그로 노출.
        // bitmappery notification(5초 자동 닫힘 + truncate)은 카피·정독에 부적합.
        showError(
          `AI ${action} ${final.status === 'failed' ? '실패' : '부분 성공'}`,
          final.error?.message ?? `상태: ${final.status} (jobId: ${final.jobId})`,
        )
      }
      console.log(`[AI] ${action} →`, final)
    } catch (e) {
      if (restorePreviousPage) {
        restorePage(previousPage)
      }
      const msg = e instanceof BackendError
        ? `${e.payload.code}: ${e.payload.message}`
        : e instanceof Error
          ? e.message
          : String(e)
      lastResult.value = { op: action, status: `error: ${msg}`, jobId: '' }
      console.error(`[AI] ${action} failed:`, e)
      showError(`AI ${action} 오류`, msg)
    } finally {
      const sessionKey = (store.state as { auth?: { sessionKey: string | null } }).auth?.sessionKey ?? null
      if (sessionKey) {
        void store.dispatch('auth/refreshCredit')
      }
      loading.value = null
      activePageIndex.value = null
    }
  }

  function requireProjectId(): string {
    if (!projectId.value) throw new Error('No project is selected')
    return projectId.value
  }
  function requirePageId(): string {
    if (!selectedPageId.value) throw new Error('No page is selected')
    return selectedPageId.value
  }
  function requireCurrentPage(proj: string, pageId: string): Page {
    const list = qc.getQueryData<PageSummary[]>(queryKeys.pages.byProject(proj)) ?? []
    const summary = list.find((p) => p.id === pageId)
    if (!summary) throw new Error(`Page ${pageId} is not loaded`)
    return { id: summary.id, projectId: summary.projectId, index: summary.index, status: summary.status }
  }
  function restorePage(pageRecord: Page | null): void {
    if (pageRecord) patchPageInCache(pageRecord.projectId, pageRecord.id, { status: pageRecord.status })
  }
  function currentUserEmail(): string | null {
    const state = store.state as { auth?: { user?: { email?: string } | null } }
    return state.auth?.user?.email ?? null
  }

  return { loading, activePageIndex, lastResult, runAction }
}

function aiActionLabel(action: AiOperationKind): string {
  return { detect: '검출', inpaint: '지움', translate: '번역', pipeline: '파이프라인' }[action] ?? action
}
