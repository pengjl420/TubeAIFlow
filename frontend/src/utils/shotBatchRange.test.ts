import { describe, expect, it } from 'vitest'
import { findShotsMissingPrompts, parseShotRangeInput } from './shotBatchRange'

const sampleShots = [
  { shot_id: 'S001' },
  { shot_id: 'S002' },
  { shot_id: 'S003' },
  { shot_id: 'S004' },
  { shot_id: 'S005' },
]

describe('parseShotRangeInput', () => {
  it('parses 1-based numeric ranges and single indices in shot order', () => {
    expect(parseShotRangeInput('1-3, 5', sampleShots)).toEqual({
      matchedIds: ['S001', 'S002', 'S003', 'S005'],
      error: '',
    })
  })

  it('supports reversed ranges, Chinese commas, and shot IDs', () => {
    expect(parseShotRangeInput('s004-s002，S005', sampleShots)).toEqual({
      matchedIds: ['S002', 'S003', 'S004', 'S005'],
      error: '',
    })
  })

  it('rejects out-of-bounds or unknown tokens with a clear message', () => {
    const result = parseShotRangeInput('1-99', sampleShots)
    expect(result.matchedIds).toEqual([])
    expect(result.error).toContain('1-99')
  })

  it('rejects empty input', () => {
    const result = parseShotRangeInput('   ', sampleShots)
    expect(result.matchedIds).toEqual([])
    expect(result.error).toBeTruthy()
  })
})

describe('findShotsMissingPrompts', () => {
  it('detects missing image_prompt for generated shots and missing motion_prompt for all shots', () => {
    const missing = findShotsMissingPrompts([
      { shot_id: 'S001', visual_source: 'generate_image', image_prompt: 'ok', motion_prompt: 'ok' },
      { shot_id: 'S002', visual_source: 'generate_image', image_prompt: '   ', motion_prompt: 'ok' },
      { shot_id: 'S003', visual_source: 'reuse_shot', image_prompt: '', motion_prompt: 'ok' },
      { shot_id: 'S004', visual_source: 'reuse_shot', image_prompt: '', motion_prompt: '  ' },
    ])
    expect(missing).toEqual(['S002', 'S004'])
  })
})
