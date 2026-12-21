import { describe, expect, it } from 'vitest'
import {
  CHANNEL_LANGUAGE_OPTIONS,
  PROMPT_ROLE_DEFAULTS,
  STORYBOARD_BATCH_SIZE_OPTIONS,
  formatLanguageShort,
  withCurrentOption,
} from './channelOptions'

describe('channelOptions', () => {
  it('preserves existing preset options without duplicating', () => {
    const result = withCurrentOption(CHANNEL_LANGUAGE_OPTIONS, 'en')
    expect(result).toHaveLength(CHANNEL_LANGUAGE_OPTIONS.length)
  })

  it('appends non-preset custom values for backward compatibility', () => {
    const langResult = withCurrentOption(CHANNEL_LANGUAGE_OPTIONS, 'pt-BR')
    expect(langResult).toHaveLength(CHANNEL_LANGUAGE_OPTIONS.length + 1)
    expect(langResult[langResult.length - 1]).toEqual({ value: 'pt-BR', label: 'pt-BR（自定义）' })

    const batchResult = withCurrentOption(STORYBOARD_BATCH_SIZE_OPTIONS, 18, v => `${v} 镜头 / 批（当前）`)
    expect(batchResult[batchResult.length - 1]).toEqual({ value: 18, label: '18 镜头 / 批（当前）' })
  })

  it('formats known and custom language codes cleanly', () => {
    expect(formatLanguageShort('en')).toBe('英语')
    expect(formatLanguageShort('zh')).toBe('简体中文')
    expect(formatLanguageShort('pt')).toBe('pt')
  })

  it('provides recommended defaults for storyboard_stage1 role', () => {
    expect(PROMPT_ROLE_DEFAULTS.storyboard_stage1).toEqual({
      output_contract: 'stage1_master_json',
      required_inputs: ['srt_file', 'xlsx_template'],
    })
  })
})
