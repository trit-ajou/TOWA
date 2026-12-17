import type {
  AiJobCreateInput,
  AiJobCreateResult,
  AiJobSnapshot,
  AiJobsBackend,
  AppBackend,
  AuthBackend,
  AuthRequestOptions,
  CurrentSessionInfo,
  EngineError,
  FilesBackend,
  LoginCredentials,
  LoginResult,
  SignupInput,
  PageSnapshotPayload,
  PageSummaryDto,
  ProjectCreateInput,
  ProjectDto,
  ProjectPatchInput,
  FolderDto,
  FolderCreateInput,
  FolderPatchInput,
  DeleteFolderQuery,
  TrashEntryDto,
  TransportArtifactDescriptor,
  TransportDocument,
  TransportDocumentPatch,
  TransportPatchOperation,
  TransportStageReport,
} from './contracts'
import { BackendError, ensureSessionKey } from './errors'

interface JsonObject {
  [key: string]: unknown
}

interface RealBackendOptions {
  serviceEngineUrl: string
  modelEngineUrl: string
}

export function createRealAppBackend(options: RealBackendOptions): AppBackend {
  return {
    auth: createRealAuthBackend(options),
    aiJobs: createRealAiJobsBackend(options),
    files: createRealFilesBackend(options),
  }
}

export function createRealAuthBackend(options: RealBackendOptions): AuthBackend {
  return {
    async signup(input: SignupInput): Promise<LoginResult> {
      const payload = await requestJson(`${options.serviceEngineUrl}/auth/signup`, {
        method: 'POST',
        body: JSON.stringify({
          email: input.email,
          password: input.password,
          invite_code: input.inviteCode,
          nickname: input.nickname,
        }),
      })
      return toLoginResult(payload)
    },

    async login(input: LoginCredentials): Promise<LoginResult> {
      const payload = await requestJson(`${options.serviceEngineUrl}/auth/login`, {
        method: 'POST',
        body: JSON.stringify({
          email: input.email,
          password: input.password,
        }),
      })
      return toLoginResult(payload)
    },

    async getCurrentUser(requestOptions: AuthRequestOptions): Promise<CurrentSessionInfo> {
      const payload = await requestJson(`${options.serviceEngineUrl}/auth/me`, {
        method: 'GET',
        headers: {
          Authorization: `Bearer ${ensureSessionKey(requestOptions.sessionKey)}`,
        },
      })
      return toCurrentSessionInfo(payload)
    },

    async unlockCloudAccess(password: string, requestOptions: AuthRequestOptions): Promise<CurrentSessionInfo> {
      const payload = await requestJson(`${options.serviceEngineUrl}/auth/cloud-access`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${ensureSessionKey(requestOptions.sessionKey)}`,
        },
        body: JSON.stringify({ password }),
      })
      return toCurrentSessionInfo(payload)
    },
  }
}

export function createRealAiJobsBackend(options: RealBackendOptions): AiJobsBackend {
  return {
    async createJob(input: AiJobCreateInput, requestOptions: AuthRequestOptions = {}): Promise<AiJobCreateResult> {
      const formData = buildAiJobMultipart(input)
      const payload = await requestJson(`${options.modelEngineUrl}/v1/jobs`, {
        method: 'POST',
        headers: authorizationHeaders(requestOptions),
        body: formData,
      })
      return toAiJobCreateResult(payload)
    },

    async getJob(jobId: string, requestOptions: AuthRequestOptions = {}): Promise<AiJobSnapshot> {
      const payload = await requestJson(`${options.modelEngineUrl}/v1/jobs/${jobId}`, {
        method: 'GET',
        headers: authorizationHeaders(requestOptions),
      })
      return toAiJobSnapshot(payload)
    },

    async getArtifact(
      jobId: string,
      artifactRef: string,
      requestOptions: AuthRequestOptions = {},
    ): Promise<Blob> {
      return requestBlob(
        `${options.modelEngineUrl}/v1/jobs/${jobId}/artifacts?artifact_ref=${encodeURIComponent(artifactRef)}`,
        {
          method: 'GET',
          headers: authorizationHeaders(requestOptions),
        },
      )
    },
  }
}

async function requestJson(url: string, init: RequestInit): Promise<JsonObject> {
  const headers = new Headers(init.headers)
  if (shouldUseJsonContentType(init.body) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  headers.set('Accept', 'application/json')

  let response: Response
  try {
    response = await fetch(url, {
      ...init,
      headers,
    })
  } catch (error) {
    throw new BackendError({
      code: 'backend_unreachable',
      message: error instanceof Error ? error.message : 'Network request failed',
      retryable: true,
      details: null,
    })
  }
  const rawText = await response.text()
  const payload = parseJsonObject(rawText)
  if (!response.ok) {
    throw new BackendError(extractError(payload, response.statusText), response.status)
  }
  return payload
}

function shouldUseJsonContentType(body: BodyInit | null | undefined): boolean {
  if (!body) {
    return false
  }
  if (typeof FormData !== 'undefined' && body instanceof FormData) {
    return false
  }
  if (typeof Blob !== 'undefined' && body instanceof Blob) {
    return false
  }
  if (typeof URLSearchParams !== 'undefined' && body instanceof URLSearchParams) {
    return false
  }
  return true
}

function buildAiJobMultipart(input: AiJobCreateInput): FormData {
  const formData = new FormData()
  const upload = input.operationKind !== 'translate'
  const mediaType = input.primaryBitmap.type || 'image/png'
  const primaryBitmapArtifact: TransportArtifactDescriptor = {
    artifact_ref: 'artifact://input/primary_bitmap',
    kind: 'bitmap',
    media_type: mediaType,
    uri: 'upload://primary_bitmap',
  }
  const metadataPayload = {
    schema_version: input.schemaVersion ?? 'v1',
    idempotency_key: input.idempotencyKey,
    operation_kind: input.operationKind,
    request_ref: input.requestRef,
    document: input.document,
    artifacts: {
      ...(input.artifacts ?? {}),
      ...(upload ? { [primaryBitmapArtifact.artifact_ref]: primaryBitmapArtifact } : {}),
    },
    runtime_context: input.runtimeContext,
  }

  formData.append(
    'metadata',
    new Blob([JSON.stringify(metadataPayload)], { type: 'application/json' }),
    'metadata.json',
  )
  if (upload) formData.append('primary_bitmap', input.primaryBitmap, 'primary-bitmap.png')
  return formData
}

function parseJsonObject(rawText: string): JsonObject {
  if (!rawText.trim()) {
    return {}
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(rawText) as unknown
  } catch {
    throw new BackendError({
      code: 'invalid_response',
      message: 'Expected a JSON object response',
      retryable: true,
      details: null,
    })
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    throw new BackendError({
      code: 'invalid_response',
      message: 'Expected a JSON object response',
      retryable: true,
      details: null,
    })
  }
  return parsed as JsonObject
}

function extractError(payload: JsonObject, fallbackMessage: string): EngineError {
  const maybeEnvelope = payload.error
  if (maybeEnvelope && typeof maybeEnvelope === 'object' && !Array.isArray(maybeEnvelope)) {
    const error = maybeEnvelope as JsonObject
    return {
      code: String(error.code ?? 'backend_error'),
      message: String(error.message ?? fallbackMessage),
      retryable: Boolean(error.retryable ?? false),
      details: toDetailsRecord(error.details),
    }
  }

  return {
    code: 'backend_error',
    message: fallbackMessage,
    retryable: false,
    details: null,
  }
}

function authorizationHeaders(options: AuthRequestOptions): HeadersInit {
  if (!options.sessionKey) {
    return {}
  }
  return {
    Authorization: `Bearer ${options.sessionKey}`,
  }
}

function toLoginResult(payload: JsonObject): LoginResult {
  return {
    sessionKey: String(payload.session_key),
    expiresIn: Number(payload.expires_in),
    ...toCurrentSessionInfo(payload),
  }
}

function toCurrentSessionInfo(payload: JsonObject): CurrentSessionInfo {
  const user = asObject(payload.user, 'user')
  return {
    user: {
      id: String(user.id),
      email: String(user.email),
      nickname: String(user.nickname),
      status: String(user.status),
      createdAt: String(user.created_at),
    },
    creditBalance: Number(payload.credit_balance),
    reservedUnits: Number(payload.reserved_units),
    cloudAccess: toCloudAccess(payload.cloud_access),
  }
}

function toCloudAccess(value: unknown): { required: boolean; granted: boolean } {
  // Older service engines don't send it: they have no cloud password, i.e. open.
  if (!value || typeof value !== 'object') return { required: false, granted: true }
  const v = value as Record<string, unknown>
  return { required: Boolean(v.required), granted: v.granted !== false }
}

function toAiJobCreateResult(payload: JsonObject): AiJobCreateResult {
  return {
    jobId: String(payload.job_id),
    pipelineId: String(payload.pipeline_id),
    status: String(payload.status) as AiJobCreateResult['status'],
    operationKind: String(payload.operation_kind) as AiJobCreateResult['operationKind'],
    requestRef: String(payload.request_ref),
    statusUrl: String(payload.status_url),
  }
}

function toAiJobSnapshot(payload: JsonObject): AiJobSnapshot {
  return {
    jobId: String(payload.job_id),
    pipelineId: String(payload.pipeline_id),
    status: String(payload.status) as AiJobSnapshot['status'],
    operationKind: String(payload.operation_kind) as AiJobSnapshot['operationKind'],
    requestRef: String(payload.request_ref),
    document: asObject(payload.document, 'document') as TransportDocument,
    documentPatch: toDocumentPatch(payload.document_patch),
    artifacts: asObject(payload.artifacts, 'artifacts') as Record<string, TransportArtifactDescriptor>,
    stageReports: Array.isArray(payload.stage_reports)
      ? payload.stage_reports.map((item) => asObject(item, 'stage_reports') as TransportStageReport)
      : [],
    error: payload.error && typeof payload.error === 'object' && !Array.isArray(payload.error)
      ? extractError({ error: payload.error as JsonObject }, 'backend_error')
      : null,
  }
}

function toDocumentPatch(value: unknown): TransportDocumentPatch {
  if (value == null) {
    return { patches: [] }
  }
  const payload = asObject(value, 'document_patch')
  return {
    ...payload,
    patches: Array.isArray(payload.patches)
      ? payload.patches.map((item) => asObject(item, 'document_patch.patches') as TransportPatchOperation)
      : [],
  } as TransportDocumentPatch
}

function asObject(value: unknown, fieldName: string): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new BackendError({
      code: 'invalid_response',
      message: `Expected ${fieldName} to be an object`,
      retryable: true,
      details: null,
    })
  }
  return value as Record<string, unknown>
}

function toDetailsRecord(value: unknown): Record<string, unknown> | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return null
  }
  return value as Record<string, unknown>
}

// --- FilesBackend (real implementation) ---

export function createRealFilesBackend(options: RealBackendOptions): FilesBackend {
  const base = options.serviceEngineUrl

  return {
    async listProjects(opts: AuthRequestOptions): Promise<ProjectDto[]> {
      const payload = await requestJson(`${base}/api/v1/projects`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      const items = Array.isArray(payload.items) ? payload.items : []
      return items.map((item) => toProjectDto(asObject(item, 'project')))
    },

    async getProject(projectId: string, opts: AuthRequestOptions): Promise<ProjectDto> {
      const payload = await requestJson(`${base}/api/v1/projects/${projectId}`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      return toProjectDto(payload)
    },

    async createProject(input: ProjectCreateInput, opts: AuthRequestOptions): Promise<ProjectDto> {
      const payload = await requestJson(`${base}/api/v1/projects`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
        body: JSON.stringify({
          id: input.id,
          name: input.name,
          source_lang: input.sourceLang,
          target_lang: input.targetLang,
          status: input.status,
          folder_id: input.folderId ?? null,
          config: input.config,
          thumbnail_url: input.thumbnailUrl,
        }),
      })
      return toProjectDto(payload)
    },

    async updateProject(projectId: string, patch: ProjectPatchInput, opts: AuthRequestOptions): Promise<ProjectDto> {
      const body: Record<string, unknown> = {}
      if (patch.name !== undefined) body.name = patch.name
      if (patch.thumbnailUrl !== undefined) body.thumbnail_url = patch.thumbnailUrl
      if (patch.sourceLang !== undefined) body.source_lang = patch.sourceLang
      if (patch.targetLang !== undefined) body.target_lang = patch.targetLang
      if (patch.status !== undefined) body.status = patch.status
      if (patch.folderId !== undefined) body.folder_id = patch.folderId
      if (patch.config !== undefined) body.config = patch.config

      const payload = await requestJson(`${base}/api/v1/projects/${projectId}`, {
        method: 'PATCH',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
        body: JSON.stringify(body),
      })
      return toProjectDto(payload)
    },

    async deleteProject(projectId: string, opts: AuthRequestOptions): Promise<void> {
      await requestJson(`${base}/api/v1/projects/${projectId}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
    },

    async restoreProject(projectId: string, opts: AuthRequestOptions): Promise<ProjectDto> {
      const payload = await requestJson(`${base}/api/v1/projects/${projectId}/restore`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      return toProjectDto(payload)
    },

    async permanentlyDeleteProject(projectId: string, opts: AuthRequestOptions): Promise<void> {
      await requestJson(`${base}/api/v1/projects/${projectId}?permanent=true`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
    },

    async listFolders(opts: AuthRequestOptions, params?: { search?: string }): Promise<FolderDto[]> {
      const url = new URL(`${base}/api/v1/folders`)
      if (params?.search) url.searchParams.set('search', params.search)
      const payload = await requestJson(url.toString(), {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      const items = Array.isArray(payload.items) ? payload.items : []
      return items.map((item) => toFolderDto(asObject(item, 'folder')))
    },

    async createFolder(input: FolderCreateInput, opts: AuthRequestOptions): Promise<FolderDto> {
      const payload = await requestJson(`${base}/api/v1/folders`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
        body: JSON.stringify({ name: input.name, parent_id: input.parentId }),
      })
      return toFolderDto(payload)
    },

    async updateFolder(folderId: string, patch: FolderPatchInput, opts: AuthRequestOptions): Promise<FolderDto> {
      const body: Record<string, unknown> = {}
      if (patch.name !== undefined) body.name = patch.name
      if (patch.parentId !== undefined) body.parent_id = patch.parentId
      const payload = await requestJson(`${base}/api/v1/folders/${folderId}`, {
        method: 'PATCH',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
        body: JSON.stringify(body),
      })
      return toFolderDto(payload)
    },

    async deleteFolder(folderId: string, query: DeleteFolderQuery, opts: AuthRequestOptions): Promise<void> {
      const url = new URL(`${base}/api/v1/folders/${folderId}`)
      if (query.mode === 'cascade-trash') url.searchParams.set('cascade', 'trash')
      else if (query.mode === 'reparent') url.searchParams.set('reparent', 'true')
      else if (query.mode === 'permanent') url.searchParams.set('permanent', 'true')
      await requestJson(url.toString(), {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
    },

    async restoreFolder(folderId: string, opts: AuthRequestOptions): Promise<FolderDto> {
      const payload = await requestJson(`${base}/api/v1/folders/${folderId}/restore`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      return toFolderDto(payload)
    },

    async listTrash(opts: AuthRequestOptions): Promise<TrashEntryDto[]> {
      const payload = await requestJson(`${base}/api/v1/trash`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      const items = Array.isArray(payload.items) ? payload.items : []
      return items.map((item) => toTrashEntryDto(asObject(item, 'trash_item')))
    },

    async listPageSummaries(projectId: string, opts: AuthRequestOptions): Promise<PageSummaryDto[]> {
      const payload = await requestJson(`${base}/api/v1/projects/${projectId}/pages`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
      const items = Array.isArray(payload.items) ? payload.items : []
      return items.map((item) => toPageSummaryDto(asObject(item, 'page_summary')))
    },

    async createPage(projectId: string, snapshot: PageSnapshotPayload, opts: AuthRequestOptions): Promise<PageSummaryDto> {
      const formData = buildSnapshotMultipart(snapshot)
      const response = await fetchWithAuth(`${base}/api/v1/projects/${projectId}/pages`, {
        method: 'POST',
        body: formData,
      }, ensureSessionKey(opts.sessionKey))
      const payload = await parseJsonResponse(response)
      return toPageSummaryDto(asObject(payload.page, 'page'))
    },

    async savePageSnapshot(pageId: string, snapshot: PageSnapshotPayload, opts: AuthRequestOptions): Promise<PageSummaryDto> {
      const formData = buildSnapshotMultipart(snapshot)
      const response = await fetchWithAuth(`${base}/api/v1/pages/${pageId}/snapshot`, {
        method: 'PUT',
        body: formData,
      }, ensureSessionKey(opts.sessionKey))
      const payload = await parseJsonResponse(response)
      return toPageSummaryDto(asObject(payload.page, 'page'))
    },

    async getPageSnapshot(pageId: string, opts: AuthRequestOptions): Promise<PageSnapshotPayload> {
      const response = await fetchWithAuth(`${base}/api/v1/pages/${pageId}/snapshot`, {
        method: 'GET',
      }, ensureSessionKey(opts.sessionKey))
      if (!response.ok) {
        const text = await response.text()
        const errorPayload = parseJsonObject(text)
        throw new BackendError(extractError(errorPayload, response.statusText), response.status)
      }
      return parseMultipartMixed(response)
    },

    async deletePage(pageId: string, opts: AuthRequestOptions): Promise<void> {
      await requestJson(`${base}/api/v1/pages/${pageId}`, {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
    },

    async getPageThumbnail(pageId: string, opts: AuthRequestOptions): Promise<Blob> {
      return requestBlob(`${base}/api/v1/pages/${pageId}/thumbnail`, {
        method: 'GET',
        headers: { Authorization: `Bearer ${ensureSessionKey(opts.sessionKey)}` },
      })
    },
  }
}

async function fetchWithAuth(url: string, init: RequestInit, sessionKey: string): Promise<Response> {
  const headers = new Headers(init.headers)
  headers.set('Authorization', `Bearer ${sessionKey}`)
  try {
    return await fetch(url, { ...init, headers })
  } catch (error) {
    throw new BackendError({
      code: 'backend_unreachable',
      message: error instanceof Error ? error.message : 'Network request failed',
      retryable: true,
      details: null,
    })
  }
}

async function parseJsonResponse(response: Response): Promise<JsonObject> {
  const rawText = await response.text()
  const payload = parseJsonObject(rawText)
  if (!response.ok) {
    throw new BackendError(extractError(payload, response.statusText), response.status)
  }
  return payload
}

async function requestBlob(url: string, init: RequestInit): Promise<Blob> {
  let response: Response
  try {
    response = await fetch(url, init)
  } catch (error) {
    throw new BackendError({
      code: 'backend_unreachable',
      message: error instanceof Error ? error.message : 'Network request failed',
      retryable: true,
      details: null,
    })
  }
  if (!response.ok) {
    const rawText = await response.text()
    const payload = parseJsonObject(rawText)
    throw new BackendError(extractError(payload, response.statusText), response.status)
  }
  return response.blob()
}

function buildSnapshotMultipart(payload: PageSnapshotPayload): FormData {
  const formData = new FormData()
  const metaJson = toSnapshotMetaJson(payload.metadata)
  formData.append('metadata', new Blob([JSON.stringify(metaJson)], { type: 'application/json' }), 'metadata.json')
  formData.append('original_image', payload.originalImage)
  formData.append('layer_blob', toOctetStreamBlob(payload.layerBlob), 'layer-blob.bin')
  formData.append('thumbnail', payload.thumbnail)
  return formData
}

function toOctetStreamBlob(blob: Blob): Blob {
  if (blob.type === 'application/octet-stream') {
    return blob
  }
  return new Blob([blob], { type: 'application/octet-stream' })
}

function toSnapshotMetaJson(meta: PageSnapshotPayload['metadata']): unknown {
  return {
    page: {
      id: meta.page.id,
      project_id: meta.page.projectId,
      index: meta.page.index,
      status: meta.page.status,
      text_blocks: [],
    },
  }
}

export async function parseMultipartMixed(response: Response): Promise<PageSnapshotPayload> {
  const contentType = response.headers.get('Content-Type') || ''
  const boundaryMatch = contentType.match(/boundary=(?:"([^"]+)"|([^\s;]+))/)
  if (!boundaryMatch) {
    throw new BackendError({
      code: 'invalid_response',
      message: 'Missing boundary in multipart/mixed response',
      retryable: false,
      details: null,
    })
  }
  const boundary = boundaryMatch[1] || boundaryMatch[2]

  const buffer = await response.arrayBuffer()
  const bytes = new Uint8Array(buffer)

  // Find boundary delimiters and parse parts
  const boundaryBytes = new TextEncoder().encode(`--${boundary}`)
  const parts = splitMultipartParts(bytes, boundaryBytes)

  const partMap: Record<string, { headers: Record<string, string>; body: Uint8Array }> = {}
  for (const part of parts) {
    const { headers, body } = parsePartHeadersAndBody(part)
    const disposition = headers['content-disposition'] || ''
    const nameMatch = disposition.match(/name="([^"]+)"/)
    if (nameMatch) {
      partMap[nameMatch[1]] = { headers, body }
    }
  }

  // Parse metadata
  if (!partMap['metadata']) {
    throw new BackendError({
      code: 'invalid_response',
      message: 'Missing metadata part in multipart response',
      retryable: false,
      details: null,
    })
  }
  const metaText = new TextDecoder().decode(partMap['metadata'].body)
  const metaJson = JSON.parse(metaText) as { page: Record<string, unknown> }
  const page = metaJson.page

  const metadata: PageSnapshotPayload['metadata'] = {
    page: {
      id: String(page.id),
      projectId: String(page.project_id),
      index: Number(page.index),
      status: String(page.status),
    },
  }

  const toBlobPart = (name: string, fallbackType: string): Blob => {
    const p = partMap[name]
    if (!p) {
      throw new BackendError({
        code: 'invalid_response',
        message: `Missing ${name} part in multipart response`,
        retryable: false,
        details: null,
      })
    }
    const type = p.headers['content-type'] || fallbackType
    return new Blob([p.body], { type })
  }

  return {
    metadata,
    originalImage: toBlobPart('original_image', 'image/png'),
    layerBlob: toBlobPart('layer_blob', 'application/octet-stream'),
    thumbnail: toBlobPart('thumbnail', 'image/png'),
  }
}

function splitMultipartParts(data: Uint8Array, boundaryBytes: Uint8Array): Uint8Array[] {
  const parts: Uint8Array[] = []
  const indices: number[] = []

  // Find all boundary positions
  for (let i = 0; i <= data.length - boundaryBytes.length; i++) {
    let match = true
    for (let j = 0; j < boundaryBytes.length; j++) {
      if (data[i + j] !== boundaryBytes[j]) {
        match = false
        break
      }
    }
    if (match) {
      indices.push(i)
    }
  }

  // Extract content between boundaries
  for (let i = 0; i < indices.length - 1; i++) {
    const start = indices[i] + boundaryBytes.length
    const end = indices[i + 1]
    // Skip leading \r\n after boundary
    let contentStart = start
    if (data[contentStart] === 0x0d && data[contentStart + 1] === 0x0a) {
      contentStart += 2
    }
    // Skip trailing \r\n before next boundary
    let contentEnd = end
    if (data[contentEnd - 2] === 0x0d && data[contentEnd - 1] === 0x0a) {
      contentEnd -= 2
    }
    if (contentStart < contentEnd) {
      parts.push(data.slice(contentStart, contentEnd))
    }
  }

  return parts
}

function parsePartHeadersAndBody(part: Uint8Array): { headers: Record<string, string>; body: Uint8Array } {
  // Find the \r\n\r\n separator between headers and body
  let separatorIdx = -1
  for (let i = 0; i < part.length - 3; i++) {
    if (part[i] === 0x0d && part[i + 1] === 0x0a && part[i + 2] === 0x0d && part[i + 3] === 0x0a) {
      separatorIdx = i
      break
    }
  }

  if (separatorIdx === -1) {
    return { headers: {}, body: part }
  }

  const headerText = new TextDecoder().decode(part.slice(0, separatorIdx))
  const body = part.slice(separatorIdx + 4)
  const headers: Record<string, string> = {}
  for (const line of headerText.split('\r\n')) {
    const colonIdx = line.indexOf(':')
    if (colonIdx > 0) {
      headers[line.substring(0, colonIdx).trim().toLowerCase()] = line.substring(colonIdx + 1).trim()
    }
  }
  return { headers, body }
}

function toProjectDto(json: Record<string, unknown>): ProjectDto {
  return {
    id: String(json.id),
    name: String(json.name),
    thumbnailUrl: json.thumbnail_url != null ? String(json.thumbnail_url) : null,
    sourceLang: String(json.source_lang),
    targetLang: String(json.target_lang),
    pageCount: Number(json.page_count ?? 0),
    status: String(json.status),
    folderId: json.folder_id != null ? String(json.folder_id) : null,
    folderPath: json.folder_path != null ? String(json.folder_path) : null,
    config: (json.config && typeof json.config === 'object' && !Array.isArray(json.config)) ? json.config as Record<string, unknown> : {},
    createdAt: String(json.created_at),
    updatedAt: String(json.updated_at),
    deletedAt: json.deleted_at != null ? String(json.deleted_at) : null,
  }
}

function toFolderDto(json: Record<string, unknown>): FolderDto {
  return {
    id: String(json.id),
    name: String(json.name),
    parentId: json.parent_id != null ? String(json.parent_id) : null,
    path: String(json.path ?? ''),
    createdAt: String(json.created_at),
    updatedAt: String(json.updated_at),
    deletedAt: json.deleted_at != null ? String(json.deleted_at) : null,
  }
}

function toTrashEntryDto(json: Record<string, unknown>): TrashEntryDto {
  const type = String(json.type)
  const item = asObject(json.item, 'trash_item.item')
  if (type === 'folder') return { type: 'folder', item: toFolderDto(item) }
  if (type === 'project') return { type: 'project', item: toProjectDto(item) }
  throw new BackendError({
    code: 'invalid_response',
    message: `unknown trash entry type: ${type}`,
    retryable: false,
    details: null,
  })
}

function toPageSummaryDto(json: Record<string, unknown>): PageSummaryDto {
  return {
    id: String(json.id),
    projectId: String(json.project_id),
    index: Number(json.index),
    status: String(json.status),
    thumbnailUrl: json.thumbnail_url != null ? String(json.thumbnail_url) : null,
    updatedAt: String(json.updated_at),
  }
}
