import { describe, expect, it } from 'vitest'
import { getErrorMessage } from './errors'

describe('getErrorMessage', () => {
  it('returns Error.message when non-empty', () => {
    expect(getErrorMessage(new Error('网络异常'))).toBe('网络异常')
  })

  it('returns string errors directly', () => {
    expect(getErrorMessage('参数无效')).toBe('参数无效')
  })

  it('falls back for empty or non-Error values', () => {
    expect(getErrorMessage(new Error('   '), '默认错误')).toBe('默认错误')
    expect(getErrorMessage(null, '默认错误')).toBe('默认错误')
    expect(getErrorMessage({ code: 500 }, '默认错误')).toBe('默认错误')
  })
})
