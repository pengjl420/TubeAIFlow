import { expect, it } from 'vitest'
import { ENGLISH_SEGMENT_MODE_KEY, loadEnglishSegmentMode, saveEnglishSegmentMode } from './voicePreferences'

function memoryStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial))
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => { data.set(key, value) },
  }
}

it('defaults to auto when no saved segmentation mode exists', () => {
  expect(loadEnglishSegmentMode(memoryStorage())).toBe('auto')
  expect(loadEnglishSegmentMode(memoryStorage({ [ENGLISH_SEGMENT_MODE_KEY]: 'invalid' }))).toBe('auto')
})

it('remembers the last selected segmentation mode', () => {
  const storage = memoryStorage()
  saveEnglishSegmentMode('lines', storage)
  expect(loadEnglishSegmentMode(storage)).toBe('lines')

  saveEnglishSegmentMode('auto', storage)
  expect(loadEnglishSegmentMode(storage)).toBe('auto')
})

it('falls back safely when storage throws', () => {
  const blocked = {
    getItem: () => { throw new Error('blocked') },
    setItem: () => { throw new Error('blocked') },
  }
  expect(loadEnglishSegmentMode(blocked)).toBe('auto')
  expect(() => saveEnglishSegmentMode('lines', blocked)).not.toThrow()
})
