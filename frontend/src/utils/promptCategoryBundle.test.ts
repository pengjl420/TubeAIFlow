import { describe, expect, it } from 'vitest'
import {
  buildExportFilename,
  parsePromptCategoryBundle,
  PROMPT_CATEGORY_BUNDLE_FORMAT,
  PROMPT_CATEGORY_BUNDLE_VERSION,
  sanitizeFilenameSegment,
} from './promptCategoryBundle'

describe('promptCategoryBundle', () => {
  it('sanitizes Windows-illegal filename characters', () => {
    expect(sanitizeFilenameSegment('基督3:风格/测试?*')).toBe('基督3_风格_测试__')
    expect(sanitizeFilenameSegment('   ')).toBe('未命名')
  })

  it('builds readable filenames for single and multiple categories', () => {
    const date = new Date(2026, 11, 19)
    expect(buildExportFilename(['基督3'], date)).toBe('TubeAiFolw-提示词分类-基督3-20261219.json')
    expect(buildExportFilename(['基督1', '基督2', '基督3'], date)).toBe(
      'TubeAiFolw-提示词分类-基督1等3个分类-20261219.json',
    )
  })

  it('parses a valid multi-category bundle and preserves prompt formatting', () => {
    const raw = JSON.stringify({
      format: PROMPT_CATEGORY_BUNDLE_FORMAT,
      version: PROMPT_CATEGORY_BUNDLE_VERSION,
      exported_at: '2026-12-19T12:00:00Z',
      categories: [
        {
          name: ' 基督3 ',
          prompts: [
            {
              title: ' 封面生成 ',
              usage_notes: '粘贴在对话C中',
              content: '  第一行\n\n第二行\n',
            },
          ],
        },
        {
          name: '空分类',
          prompts: [],
        },
      ],
    })

    const parsed = parsePromptCategoryBundle(raw)
    expect(parsed).toEqual({
      format: PROMPT_CATEGORY_BUNDLE_FORMAT,
      version: PROMPT_CATEGORY_BUNDLE_VERSION,
      exported_at: '2026-12-19T12:00:00Z',
      categories: [
        {
          name: '基督3',
          prompts: [
            {
              title: '封面生成',
              usage_notes: '粘贴在对话C中',
              content: '  第一行\n\n第二行\n',
            },
          ],
        },
        {
          name: '空分类',
          prompts: [],
        },
      ],
    })
  })

  it('rejects invalid JSON, unsupported formats, reserved category names, and blank prompts', () => {
    expect(() => parsePromptCategoryBundle('{bad json')).toThrow('不是有效的 JSON')
    expect(() => parsePromptCategoryBundle(JSON.stringify({ format: 'other', version: 1, categories: [] })))
      .toThrow('格式或版本不受支持')
    expect(() => parsePromptCategoryBundle(JSON.stringify({
      format: PROMPT_CATEGORY_BUNDLE_FORMAT,
      version: PROMPT_CATEGORY_BUNDLE_VERSION,
      categories: [{ name: '全部', prompts: [] }],
    }))).toThrow('分类名称无效')
    expect(() => parsePromptCategoryBundle(JSON.stringify({
      format: PROMPT_CATEGORY_BUNDLE_FORMAT,
      version: PROMPT_CATEGORY_BUNDLE_VERSION,
      categories: [{ name: '测试', prompts: [{ title: '标题', content: '   ' }] }],
    }))).toThrow('提示词内容为空')
  })
})
