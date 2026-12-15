import { expect, it } from 'vitest'
import { generationTime } from './voiceTime'

const task = { started_at: '2026-01-01T00:00:00Z', finished_at: null, duration_seconds: 30 }
const now = new Date('2026-01-01T01:02:03Z')

it('updates running TTS time even when the list is cached', () => {
  expect(generationTime({ ...task, status: 'running' }, now)).toBe('1:02:03')
})

it('keeps the final server duration and hides missing timing data', () => {
  for (const status of ['completed', 'failed'] as const) {
    expect(generationTime({ ...task, status, finished_at: '2026-01-01T00:00:30Z' }, now)).toBe('00:30')
    expect(generationTime({ ...task, status }, now)).toBe('—')
  }
  expect(generationTime({ ...task, status: 'paused' }, now)).toBe('—')
})
