import type { Shot } from '../api/shotBooks'

export interface ShotRangeParseResult {
  matchedIds: string[]
  error: string
}

/**
 * Parse quick-selection range expressions against an ordered shot list.
 * Supports 1-based indices ("1-20", "1-10, 15, 30-40") and shot IDs ("S001-S020", "S005").
 */
export function parseShotRangeInput(
  raw: string,
  shots: Pick<Shot, 'shot_id'>[],
): ShotRangeParseResult {
  const trimmed = raw.trim()
  if (!trimmed) {
    return { matchedIds: [], error: '请输入序号或编号区间，如 1-20 或 S001-S020。' }
  }
  if (!shots.length) {
    return { matchedIds: [], error: '当前文档没有可选镜头。' }
  }

  const indexById = new Map<string, number>()
  shots.forEach((shot, index) => {
    indexById.set(shot.shot_id.trim().toLowerCase(), index)
  })

  const resolveEndpoint = (token: string): number | null => {
    const clean = token.trim()
    if (!clean) return null
    if (/^\d+$/.test(clean)) {
      const ordinal = Number(clean)
      if (!Number.isSafeInteger(ordinal) || ordinal < 1 || ordinal > shots.length) return null
      return ordinal - 1
    }
    const exact = indexById.get(clean.toLowerCase())
    return exact ?? null
  }

  const tokens = trimmed.split(/[,，;；\s]+/).filter(Boolean)
  const selected = new Set<string>()
  const invalidTokens: string[] = []

  for (const token of tokens) {
    const rangeMatch = token.match(/^([^-~～]+)[-~～]([^-~～]+)$/)
    if (rangeMatch) {
      const start = resolveEndpoint(rangeMatch[1])
      const end = resolveEndpoint(rangeMatch[2])
      if (start === null || end === null) {
        invalidTokens.push(token)
        continue
      }
      const from = Math.min(start, end)
      const to = Math.max(start, end)
      for (let i = from; i <= to; i++) {
        selected.add(shots[i].shot_id)
      }
      continue
    }

    const single = resolveEndpoint(token)
    if (single === null) {
      invalidTokens.push(token)
      continue
    }
    selected.add(shots[single].shot_id)
  }

  if (invalidTokens.length) {
    return {
      matchedIds: [],
      error: `无法识别：${invalidTokens.slice(0, 3).join('、')}（有效序号 1–${shots.length}，或使用镜头编号如 ${shots[0].shot_id}）`,
    }
  }

  const ordered = shots.filter(shot => selected.has(shot.shot_id)).map(shot => shot.shot_id)
  return { matchedIds: ordered, error: '' }
}

/**
 * Frontend pre-flight check matching backend shot prompt validation.
 */
export function findShotsMissingPrompts(
  shots: Pick<Shot, 'shot_id' | 'visual_source' | 'image_prompt' | 'motion_prompt'>[],
): string[] {
  return shots
    .filter(shot => !shot.motion_prompt.trim() || (shot.visual_source !== 'reuse_shot' && !shot.image_prompt.trim()))
    .map(shot => shot.shot_id)
}
