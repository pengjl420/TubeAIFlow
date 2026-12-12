import { afterEach, expect, it, vi } from 'vitest'
import { apiClient } from './client'
import { listReader } from './listCache'

afterEach(() => { vi.restoreAllMocks() })

it('skips unchanged polling and isolates previews across workspaces', async () => {
  const state = { scope: 'first', voice: 1 }
  vi.spyOn(apiClient, 'get').mockResolvedValue({ data: { success: true, data: state } })
  const fetchRows = vi.fn(async () => [{ id: 'voice1' }])
  const read = listReader('voice', fetchRows)
  await read(false)
  expect(await read(true)).toBeUndefined()
  expect(fetchRows).toHaveBeenCalledTimes(1)
  const preview = vi.fn()
  await read(false, preview)
  expect(preview).toHaveBeenCalledOnce()
  state.scope = 'second'
  await read(true, preview)
  expect(preview).toHaveBeenCalledOnce()
  state.voice++
  await read(true)
  expect(fetchRows).toHaveBeenCalledTimes(4)
})

it('falls back to the list when revision checks fail', async () => {
  vi.spyOn(apiClient, 'get').mockRejectedValue(new Error('offline'))
  const read = listReader('books', async () => [{ id: 'book' }])
  expect(await read(true)).toEqual([{ id: 'book' }])
})
