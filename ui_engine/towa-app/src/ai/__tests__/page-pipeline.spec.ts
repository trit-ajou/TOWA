import { expect, it } from 'vitest'
import type { AiJobCreateInput, AiJobSnapshot } from '@/backend/contracts'
import { runPagePipeline } from '../page-pipeline'

const input = {
  operationKind: 'pipeline', idempotencyKey: 'page:v1',
  document: { id: 'page', text_blocks: [{ block_id: 'old' }] },
} as AiJobCreateInput
function snapshot(op: AiJobCreateInput['operationKind']): AiJobSnapshot {
  const patch = op === 'inpaint'
    ? { op: 'add_layer', payload: { layer: { source_ref: 'image' } } }
    : { op: 'replace_text_blocks', payload: { text_blocks: [{ block_id: 'new', translated_text: op === 'translate' ? '안녕' : '' }] } }
  return {
    operationKind: op, jobId: op, status: 'succeeded', documentPatch: { patches: [patch] },
    document: input.document, stageReports: [], artifacts: {},
    pipelineId: 'page', requestRef: 'page', error: null,
  }
}

it('overlaps independent jobs and applies only translated blocks with the image job', async () => {
  const calls: AiJobCreateInput[] = []
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const pending = runPagePipeline(input, async (job) => {
    calls.push(job)
    if (job.operationKind === 'inpaint') await gate
    if (job.operationKind === 'translate') release()
    return snapshot(job.operationKind)
  })
  expect(calls.map(c => c.operationKind)).toEqual(['detect', 'inpaint'])
  const result = await pending
  expect(calls[2].document.text_blocks).toEqual([{ block_id: 'new', translated_text: '' }])
  expect(new Set(calls.map(c => c.idempotencyKey)).size).toBe(3)
  expect(result.jobId).toBe('inpaint')
  expect(result.operationKind).toBe('pipeline')
  expect(result.documentPatch.patches.map(p => p.op)).toEqual(['replace_text_blocks', 'add_layer'])
  expect(result.documentPatch.patches[0].payload.text_blocks).toEqual([{ block_id: 'new', translated_text: '안녕' }])
})

it('waits for the sibling on failure and skips translation after failed detection', async () => {
  const calls: string[] = []
  await expect(runPagePipeline(input, async ({ operationKind: op }) => {
    calls.push(op)
    if (op === 'detect') return { ...snapshot(op), status: 'failed', error: { code: 'ocr', message: 'OCR 실패', retryable: false, details: null } }
    await new Promise(resolve => setTimeout(resolve, 10))
    calls.push('finished')
    return snapshot(op)
  })).rejects.toThrow('OCR 실패')
  expect(calls).toEqual(['detect', 'inpaint', 'finished'])
})

it('never translates the old layers when OCR finds nothing', async () => {
  const calls: string[] = []
  await expect(runPagePipeline(input, async ({ operationKind: op }) => {
    calls.push(op)
    const response = snapshot(op)
    if (op === 'detect') response.documentPatch.patches[0].payload.text_blocks = []
    return response
  })).rejects.toThrow('번역할 텍스트')
  expect(calls).toEqual(['detect', 'inpaint'])
})

it('rejects a partial image result even if translation succeeded', async () => {
  await expect(runPagePipeline(input, async ({ operationKind: op }) => {
    const response = snapshot(op)
    if (op === 'inpaint') response.status = 'partial'
    return response
  })).rejects.toThrow('inpaint partial')
})
