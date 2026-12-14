import { afterEach, describe, expect, it } from 'vitest'

import { API_BASE_URL, apiClient, ApiError, setApiAuthToken, toApiError, unwrap, withApiAuthUrl } from './client'


describe('API error handling', () => {
  afterEach(() => {
    setApiAuthToken(null)
  })

  it('attaches and clears bearer token via request interceptor for desktop shell auth', async () => {
    setApiAuthToken('desktop-secret-token')
    const handlers = (apiClient.interceptors.request as unknown as {
      handlers: Array<{ fulfilled?: (config: { headers: Record<string, string> }) => { headers: Record<string, string> } }>
    }).handlers
    const fulfilled = handlers.find(h => typeof h?.fulfilled === 'function')?.fulfilled
    expect(fulfilled).toBeDefined()

    const withToken = fulfilled!({ headers: {} })
    expect(withToken.headers.Authorization).toBe('Bearer desktop-secret-token')

    setApiAuthToken(null)
    const withoutToken = fulfilled!({ headers: {} })
    expect(withoutToken.headers.Authorization).toBeUndefined()
  })

  it('appends api_token query parameter to direct media and download URLs only when authenticated', () => {
    const raw = `${API_BASE_URL}/voices/demo/audio?v=1`
    expect(withApiAuthUrl(raw)).toBe(raw)

    setApiAuthToken('desktop-media-token')
    expect(() => withApiAuthUrl('https://example.org/audio')).toThrow()
    expect(withApiAuthUrl(raw)).toBe(`${raw}&api_token=desktop-media-token`)

    setApiAuthToken(null)
    expect(withApiAuthUrl(raw)).toBe(raw)
  })
  it('preserves the engine error code, status, and response details', () => {
    const error = toApiError({
      message: 'Request failed',
      response: {
        status: 409,
        data: {
          error: '模型尚未安装',
          code: 'MODEL_NOT_INSTALLED',
          model_id: 'whisper-large-v3',
        },
      },
    })

    expect(error).toBeInstanceOf(ApiError)
    expect(error.message).toBe('模型尚未安装')
    expect(error.code).toBe('MODEL_NOT_INSTALLED')
    expect(error.status).toBe(409)
    expect(error.details).toMatchObject({ model_id: 'whisper-large-v3' })
  })

  it('preserves error codes from unsuccessful envelopes', () => {
    expect(() => unwrap({
      data: { success: false, error: '显存不足', code: 'GPU_OUT_OF_MEMORY' },
    })).toThrow(expect.objectContaining({
      name: 'ApiError',
      code: 'GPU_OUT_OF_MEMORY',
    }))
  })

  it('shows a plain FastAPI detail message when subtitle alignment is busy', () => {
    const detail = '已有字幕对齐正在运行，请完成后再试'
    const error = toApiError({ message: 'Request failed with status code 409', response: { status: 409, data: { detail } } })

    expect(error.message).toBe(detail)
    expect(error.status).toBe(409)
  })
})
