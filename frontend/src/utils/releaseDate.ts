export function matchesReleaseDate(filter: string, tag?: string | null) {
  return !filter || (filter === 'unset' ? !tag : filter === tag)
}

export function compareByReleaseDate<T extends { release_date?: string | null }>(isComplete: (record: T) => boolean) {
  return (a: T, b: T) => (b.release_date ?? '').localeCompare(a.release_date ?? '')
    || Number(isComplete(a)) - Number(isComplete(b))
}

export function releaseDateFromToday(offset: number, now = new Date()) {
  const date = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset)
  return `${date.getFullYear()}${String(date.getMonth() + 1).padStart(2, '0')}${String(date.getDate()).padStart(2, '0')}`
}

export function shiftReleaseDate(tag: string, days: number) {
  if (!/^[0-9]{8}$/.test(tag)) return null
  const date = new Date(`${tag.slice(0, 4)}-${tag.slice(4, 6)}-${tag.slice(6)}T00:00:00Z`)
  if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10).replace(/-/g, '') !== tag) return null
  date.setUTCDate(date.getUTCDate() + days)
  if (date.getUTCFullYear() < 1 || date.getUTCFullYear() > 9999) return null
  return date.toISOString().slice(0, 10).replace(/-/g, '')
}

export function productionReleaseTone(tag: string, now: Date) {
  if (!shiftReleaseDate(tag, 0)) return
  const releaseTime = new Date(`${tag.slice(0, 4)}-${tag.slice(4, 6)}-${tag.slice(6)}T18:00:00`)
  const hoursUntilRelease = (releaseTime.getTime() - now.getTime()) / 3_600_000
  if (hoursUntilRelease >= 0 && hoursUntilRelease <= 36) return 'red'
  if (hoursUntilRelease > 36 && hoursUntilRelease <= 60) return 'yellow'
}
