type Box = { left: number; top: number; width: number; height: number; meta?: { writingMode?: string; readingOrder?: number } }
type Pixels = Pick<ImageData, 'data' | 'width' | 'height'>

// Widen only freshly detected boxes. The original bitmap still contains the
// Japanese lettering, so inspect the two strips outside each OCR rectangle.
export function expandDialogueBoxes(boxes: Box[], image: Pixels) {
  const { width, height, data } = image
  const groups = verticalGroups(boxes, image)
  const frames = groups.map(g => g.frame)
  const originals = frames.map(b => ({ left: b.left, right: b.left + b.width, top: b.top, bottom: b.top + b.height }))
  for (const [i, box] of frames.entries()) {
    const { left, right, top, bottom } = originals[i]
    if (left < 0 || right > width || top < 0 || bottom > height) continue
    let min = 0, max = width
    for (const other of originals) {
      if (other.bottom <= top || other.top >= bottom) continue
      // Share the gap symmetrically, independent of the returned block order.
      if (other.right <= left) min = Math.max(min, Math.ceil((other.right + left) / 2))
      if (other.left >= right) max = Math.min(max, Math.floor((other.left + right) / 2))
    }
    // A white page or an open caption must not consume the entire canvas.
    const limit = Math.min(Math.ceil(box.height * 0.65), Math.ceil(width * 0.06))
    const padding = Math.max(3, Math.round(width * 0.008))
    function space(direction: number) {
      let distance = 0
      for (; distance < limit + padding; distance++) {
        const x = direction < 0 ? Math.floor(left) - 1 - distance : Math.ceil(right) + distance
        if (x < min || x >= max) break
        for (let y = Math.floor(top); y < bottom; y++) {
          const p = (y * width + x) * 4
          if (Math.min(data[p], data[p+1], data[p+2], data[p+3]) < 230) {
            return Math.max(0, distance - padding)
          }
        }
      }
      return Math.max(0, distance - padding)
    }
    const extraLeft = space(-1)
    box.left -= extraLeft
    box.width += extraLeft + space(1)
  }
  for (const { frame, parts } of groups) {
    if (parts.length === 1) continue
    const height = Math.floor(frame.height / parts.length)
    parts.forEach((b, i) => Object.assign(b, {
      left: frame.left, top: frame.top + i * height, width: frame.width, height,
    }))
  }
}

// Two nearby OCR columns can belong to the same balloon. Keep their IDs
// and editable layers separate, but let horizontal translations read downward.
function verticalGroups(boxes: Box[], image: Pixels) {
  const order = (b: Box) => b.meta?.readingOrder ?? Infinity
  const groups: { frame: Box; parts: Box[] }[] = []
  for (const next of [...boxes].sort((a, b) => order(a) - order(b))) {
    const group = groups[groups.length - 1]
    const last = group?.parts[group.parts.length - 1]
    if (last && order(next) === order(last) + 1 &&
        last.meta?.writingMode === 'vertical' && next.meta?.writingMode === 'vertical') {
      const frame = group.frame
      const gap = frame.left - (next.left + next.width)
      const bottom = Math.max(frame.top + frame.height, next.top + next.height)
      const top = Math.min(frame.top, next.top)
      const combined = { left: next.left, top, width: frame.left + frame.width - next.left, height: bottom - top }
      if (gap >= 1 && gap <= Math.min(next.width, last.width) / 3 &&
          Math.abs(last.top - next.top) < Math.min(last.height, next.height) / 4 &&
          combined.height >= combined.width && combined.height >= 40 * (group.parts.length + 1) &&
          clearGap(frame, next, combined, image, boxes.filter(b => b !== next && !group.parts.includes(b)))) {
        group.frame = combined
        group.parts.push(next)
        continue
      }
    }
    groups.push({ frame: next, parts: [next] })
  }
  return groups
}

function clearGap(a: Box, b: Box, union: Box, image: Pixels, others: Box[]) {
  if (others.some(o => o.left < union.left + union.width && o.left + o.width > union.left &&
      o.top < union.top + union.height && o.top + o.height > union.top)) return false
  if (union.left < 0 || union.top < 0 || union.left + union.width > image.width ||
      union.top + union.height > image.height) return false
  for (let y = Math.floor(union.top); y < union.top + union.height; y++) {
    for (let x = Math.floor(union.left); x < union.left + union.width; x++) {
      if ((x >= Math.floor(a.left) && y >= Math.floor(a.top) && y < a.top + a.height) ||
          (x < b.left + b.width && y >= Math.floor(b.top) && y < b.top + b.height)) continue
      const p = (y * image.width + x) * 4
      if (Math.min(image.data[p], image.data[p+1], image.data[p+2], image.data[p+3]) < 230) return false
    }
  }
  return true
}

export async function sizeNewDialogueBoxes(boxes: Box[], source?: Blob) {
  if (!source || !boxes.length) return
  const bitmap = await createImageBitmap(source)
  try {
    const canvas = document.createElement('canvas')
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    const context = canvas.getContext('2d')
    if (!context) throw new Error('식자 영역을 계산할 수 없습니다.')
    context.drawImage(bitmap, 0, 0)
    expandDialogueBoxes(boxes, context.getImageData(0, 0, bitmap.width, bitmap.height))
  } finally {
    bitmap.close()
  }
}
