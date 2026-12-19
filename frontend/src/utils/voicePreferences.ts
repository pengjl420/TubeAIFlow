export type EnglishSegmentMode = 'auto' | 'lines'

export const ENGLISH_SEGMENT_MODE_KEY = 'tube.voice.englishMode'

export function loadEnglishSegmentMode(storage?: Pick<Storage, 'getItem'>): EnglishSegmentMode {
  try {
    const store = storage ?? (typeof localStorage !== 'undefined' ? localStorage : undefined)
    return store?.getItem(ENGLISH_SEGMENT_MODE_KEY) === 'lines' ? 'lines' : 'auto'
  } catch {
    return 'auto'
  }
}

export function saveEnglishSegmentMode(mode: EnglishSegmentMode, storage?: Pick<Storage, 'setItem'>): void {
  try {
    const store = storage ?? (typeof localStorage !== 'undefined' ? localStorage : undefined)
    store?.setItem(ENGLISH_SEGMENT_MODE_KEY, mode)
  } catch {
    // Storage may be blocked. Keep the selection in memory for this session.
  }
}
