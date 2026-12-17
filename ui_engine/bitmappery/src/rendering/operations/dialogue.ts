type Measure = (line: string, size: number) => number

// Keep explicit line breaks. Only break inside an unspaced word if even a
// fresh line is too narrow, keeping closing punctuation with the previous glyph.
function wrap(value: string, fits: (line: string) => boolean): string[] {
    const lines: string[] = []
    for (const paragraph of value.split(/\r?\n/)) {
        let line = ''
        for (const word of paragraph.trim().split(/\s+/)) {
            const next = line ? line + ' ' + word : word
            if (fits(next)) {
                line = next
                continue
            }
            if (line) lines.push(line)
            line = ''
            for (const part of word.match(/.[?!.,…。，！？)」』”’]*/gu) ?? []) {
                if (line && !fits(line + part)) {
                    lines.push(line)
                    line = ''
                }
                line += part
            }
        }
        lines.push(line)
    }
    return lines
}

export function fitDialogue(value: string, width: number, height: number, preferred: number, measure: Measure, lineHeight = 0) {
    if (!Number.isFinite(preferred) || preferred <= 0) throw new RangeError('Invalid dialogue font size')
    // Fit against the loaded font, without writing soft breaks into the translation.
    let largest: { size: number; leading: number; lines: string[] } | undefined
    for (let size = Math.max(1, Math.floor(Math.min(preferred, height))); ; size--) {
        if (largest && size < largest.size * 0.75) return largest
        const leading = Math.ceil(lineHeight > 0 ? Math.max(size, lineHeight * size / preferred) : size * 1.25)
        const fits = (s: string) => measure(s, size) <= width - 2
        const lines = wrap(value, fits)
        if (size === 1 || (lines.length * leading <= height && lines.every(fits))) {
            largest ??= { size, leading, lines }
            // Sacrifice a little size if that keeps Korean words intact.
            if (size === 1 || value.split(/\s+/).every(fits)) return { size, leading, lines }
        }
    }
}
