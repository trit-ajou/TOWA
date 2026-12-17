import { describe, expect, it } from 'vitest'
import { expandDialogueBoxes } from '../dialogue-boxes'
import { fitDialogue } from '../../../../bitmappery/src/rendering/operations/dialogue'

describe('automatic dialogue layout', () => {
  const measure = (s: string, size: number) => Array.from(s).length * size
  it('fits long Korean lines in vertical OCR boxes without losing text', () => {
    const value = '그냥 살다 보니 아무 일도 안 일어나고'
    const result = fitDialogue(value, 56, 176, 24, measure)
    expect(result.lines.join('').replace(/ /g, '')).toBe(value.replace(/ /g, ''))
    expect(result.lines.length).toBeGreaterThan(1)
    expect(result.lines.length * result.leading).toBeLessThanOrEqual(176)
    expect(result.lines.every(s => measure(s, result.size) <= 56)).toBe(true)
    expect(result.size).toBeLessThan(24)
  })
  it('rejects invalid font sizes before fitting', () => {
    expect(() => fitDialogue('안녕', 80, 80, NaN, measure)).toThrow(RangeError)
  })
  it('keeps explicit line breaks and avoids dangling punctuation', () => {
    const { lines } = fitDialogue('나랑\n러브코미디 해볼까?', 96, 200, 24, measure)
    expect(lines[0]).toBe('나랑')
    expect(lines[lines.length - 1]).toBe('해볼까?')
    expect(lines.join('')).toContain('러브코미디')
  })
  it('fits long unspaced text, preserving empty lines and emoji', () => {
    const { lines } = fitDialogue('가나다라마\n\n🙂!', 52, 200, 24, measure)
    expect(lines.join('')).toBe('가나다라마🙂!')
    expect(lines).toContain('')
    expect(lines[lines.length - 1]).toBe('🙂!')
  })
  it('limits expansion to white space before ink, neighbours and page edges', () => {
    const data = new Uint8ClampedArray(200 * 100 * 4).fill(255)
    data.fill(0, (50 * 200 + 20) * 4, (50 * 200 + 21) * 4)
    const a = { left: 50, top: 10, width: 24, height: 80 }
    const b = { ...a, left: 135 }
    expandDialogueBoxes([a,b], { data, width: 200, height: 100 })
    expect(a.left).toBeGreaterThan(20)
    expect(a.width).toBeGreaterThan(24)
    expect(a.left+a.width).toBeLessThanOrEqual(b.left)
    expect(b.left+b.width).toBeLessThanOrEqual(200)
  })
  it('keeps the original box when the background is busy', () => {
    const a = { left: 30, top: 10, width: 24, height: 70 }
    const original = { ...a }
    expandDialogueBoxes([a], { data: new Uint8ClampedArray(100*100*4), width: 100, height: 100 })
    expect(a).toEqual(original)
  })
})

it('stacks neighbouring vertical fragments in reading order unless a border separates them', () => {
  const data = new Uint8ClampedArray(200 * 200 * 4).fill(255)
  const pair = () => [1, 0].map(n => ({
    left: 85 - n * 32, top: 40, width: 30, height: 120,
    meta: { writingMode: 'vertical', readingOrder: n },
  }))
  const [later, first] = pair()
  expandDialogueBoxes([later, first], { data, width: 200, height: 200 })
  expect(first.top + first.height).toBeLessThanOrEqual(later.top)
  expect(first.left).toBe(later.left)
  expect(first.width).toBe(later.width)
  for (let y = 0; y < 200; y++) data[(y * 200 + 84) * 4] = 0
  const separate = pair()
  expandDialogueBoxes(separate, { data, width: 200, height: 200 })
  expect(separate.map(b => b.top)).toEqual([40, 40])
})
