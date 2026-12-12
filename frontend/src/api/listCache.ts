import { apiClient, unwrap } from './client'

type Domain = 'voice' | 'books' | 'productions'
type State = Record<Domain, number> & { scope: string }
const memory = new Map<string, unknown[]>()

// Validate the workspace and revision before showing any saved rows. Cache failure
// must never prevent a fresh read from the local engine.
async function state() {
  try { return unwrap<State>(await apiClient.get('/list-state', { timeout: 1200 })) }
  catch { return null }
}

function persistent<T>(domain: Domain, key: string, rows?: T[]): Promise<T[] | undefined> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('TubeAiFolw-list-v1', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('lists')
    request.onerror = request.onblocked = () => reject()
    request.onsuccess = () => {
      const db = request.result
      try {
        const store = db.transaction('lists', rows ? 'readwrite' : 'readonly').objectStore('lists')
        const op = rows ? store.put({ key, rows }, domain) : store.get(domain)
        op.onsuccess = () => resolve(op.result?.key === key ? op.result.rows : undefined)
        op.onerror = () => reject()
      } catch (error) { reject(error) }
      finally { db.close() }
    }
  })
}

export function listReader<T>(domain: Domain, fetchRows: () => Promise<T[]>) {
  let previous = ''
  return async (poll: boolean, preview?: (rows: T[]) => void) => {
    const current = await state()
    const key = current ? current.scope + '/' + domain + '/' + current[domain] : ''
    if (poll && key && key === previous) return
    let pending = true
    if (key && preview) {
      const local = memory.get(key) as T[] | undefined
      if (local) preview(structuredClone(local))
      else void persistent<T>(domain, key).then(rows => {
        if (pending && Array.isArray(rows)) preview(rows)
      }).catch(() => {})
    }
    let rows: T[]
    try { rows = await fetchRows() }
    finally { pending = false }
    previous = key
    if (key) {
      for (const old of memory.keys()) if (old.includes('/' + domain + '/')) memory.delete(old)
      memory.set(key, structuredClone(rows))
      // Keep diagnostics, transcript data and provider inputs out of browser storage.
      const safe = JSON.parse(JSON.stringify(rows, (field, value) =>
        /error|message|prompt|path|config|token|password|secret|segments$|^text$/i.test(field)
          && !['completed_segments', 'total_segments'].includes(field) ? undefined : value))
      void persistent(domain, key, safe).catch(() => {})
    }
    return rows
  }
}
