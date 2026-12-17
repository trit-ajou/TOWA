import type { AiJobCreateInput, AiJobSnapshot } from '@/backend/contracts'

type Step = Exclude<AiJobCreateInput['operationKind'], 'pipeline'>

export async function runPagePipeline(
  input: AiJobCreateInput,
  submit: (job: AiJobCreateInput) => Promise<AiJobSnapshot>,
): Promise<AiJobSnapshot> {
  async function step(operationKind: Step, blocks: unknown[] = []) {
    const result = await submit({
      ...input,
      operationKind,
      idempotencyKey: input.idempotencyKey + ':' + operationKind,
      document: { ...input.document, text_blocks: blocks },
    })
    if (result.status !== 'succeeded') {
      throw new Error(result.error?.message || operationKind + ' ' + result.status)
    }
    return result
  }

  async function translatePage() {
    const detected = await step('detect')
    const blocks = detected.documentPatch.patches.find(p => p.op === 'replace_text_blocks')?.payload.text_blocks
    if (!Array.isArray(blocks) || !blocks.length) throw new Error('번역할 텍스트가 검출되지 않았습니다.')
    const translated = await step('translate', blocks)
    return { detected, translated }
  }

  // Keep the page busy until both jobs settle. Apply the two layers in a single save.
  const [text, image] = await Promise.allSettled([translatePage(), step('inpaint')])
  if (text.status === 'rejected') throw text.reason
  if (image.status === 'rejected') throw image.reason
  const { detected, translated } = text.value
  const painted = image.value
  // The bitmap download is scoped to the inpaint job. OCR blocks are superseded by translation.
  return {
    ...painted,
    operationKind: 'pipeline',
    document: { ...painted.document, text_blocks: translated.document.text_blocks },
    documentPatch: { patches: [...translated.documentPatch.patches, ...painted.documentPatch.patches] },
    stageReports: [...detected.stageReports, ...translated.stageReports, ...painted.stageReports],
  }
}
