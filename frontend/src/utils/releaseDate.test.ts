import { describe, expect, it } from 'vitest'
import { compareByReleaseDate, productionReleaseTone, releaseDateFromToday, shiftReleaseDate } from './releaseDate'

const today = new Date(2026, 11, 30, 23, 45)

it('sorts by descending release date, then puts incomplete records first within each date', () => {
  const records = [
    { id: 'undated-done', release_date: null, done: true },
    { id: 'older-pending', release_date: '20261231', done: false },
    { id: 'newer-done', release_date: '20270101', done: true },
    { id: 'undated-pending', done: false },
    { id: 'newer-pending', release_date: '20270101', done: false },
  ]

  expect(records.sort(compareByReleaseDate(record => record.done)).map(record => record.id)).toEqual([
    'newer-pending', 'newer-done', 'older-pending', 'undated-pending', 'undated-done',
  ])
})

describe('release date calendar', () => {
  it('calculates the default and filter bounds across the end of a year', () => {
    expect(releaseDateFromToday(2, today)).toBe('20270101')
    expect(releaseDateFromToday(-2, today)).toBe('20261228')
    expect(releaseDateFromToday(7, today)).toBe('20270106')
  })

  it('steps across month and year boundaries and respects the supported date range', () => {
    expect(shiftReleaseDate('20240229', 1)).toBe('20240301')
    expect(shiftReleaseDate('20270101', -1)).toBe('20261231')
    expect(shiftReleaseDate('20260229', 1)).toBeNull()
    expect(shiftReleaseDate('00010101', -1)).toBeNull()
    expect(shiftReleaseDate('99991231', 1)).toBeNull()
  })

  it.each([
    ['2026-12-30T05:59:59.999', undefined],
    ['2026-12-30T06:00:00.000', 'yellow'],
    ['2026-12-31T05:59:59.999', 'yellow'],
    ['2026-12-31T06:00:00.000', 'red'],
    ['2027-01-01T18:00:00.000', 'red'],
    ['2027-01-01T18:00:00.001', undefined],
  ] as const)('uses the time remaining until local 18:00 at %s', (currentTime, tone) => {
    expect(productionReleaseTone('20270101', new Date(currentTime))).toBe(tone)
  })
})
