import axios from 'axios'

interface DesktopRuntimeBridge {
  apiBaseUrl?: string
  apiToken?: string
  mediaToken?: string
}

declare global {
  interface Window {
    __TUBE_RUNTIME__?: DesktopRuntimeBridge
  }
}

const runtimeBridge = typeof window !== 'undefined' ? window.__TUBE_RUNTIME__ : undefined
const launchPort = import.meta.env.VITE_API_PORT
const DEFAULT_API_BASE_URL = `http://127.0.0.1:${launchPort || '18080'}/api`
// A desktop shell bridge or launcher-selected fallback port must override an
// address saved by an earlier run that used the preferred port.
export let API_BASE_URL = runtimeBridge?.apiBaseUrl
  || (launchPort
    ? DEFAULT_API_BASE_URL
    : (typeof localStorage !== 'undefined' && localStorage.getItem('tube_api_base_url')) || DEFAULT_API_BASE_URL)

let mediaToken = runtimeBridge?.mediaToken || import.meta.env.VITE_MEDIA_TOKEN || null
let apiAuthToken: string | null = runtimeBridge?.apiToken || import.meta.env.VITE_API_TOKEN || null

interface ApiEnvelope<T> {
  success: boolean
  data?: T
  error?: string
  code?: string
}

export class ApiError extends Error {
  readonly code?: string
  readonly status?: number
  readonly details?: unknown

  constructor(message: string, options: { code?: string, status?: number, details?: unknown } = {}) {
    super(message)
    this.name = 'ApiError'
    this.code = options.code
    this.status = options.status
    this.details = options.details
  }
}

interface AxiosLikeError {
  message?: string
  response?: {
    status?: number
    data?: {
      detail?: string | { error?: string, code?: string }
      error?: string
      code?: string
      [key: string]: unknown
    }
  }
}

export function toApiError(error: AxiosLikeError): ApiError {
  const data = error.response?.data
  const detail = typeof data?.detail === 'string' ? undefined : data?.detail
  const message = (typeof data?.detail === 'string' ? data.detail : detail?.error)
    || data?.error
    || error.message
    || '请求失败'
  return new ApiError(message, {
    code: detail?.code || data?.code,
    status: error.response?.status,
    details: data,
  })
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 30000,
})

export function setApiAuthToken(token: string | null): void {
  mediaToken = null
  apiAuthToken = token && token.trim() ? token.trim() : null
}

export function setApiBaseUrl(baseUrl: string): void {
  API_BASE_URL = baseUrl
  apiClient.defaults.baseURL = baseUrl
}

export function withApiAuthUrl(rawUrl: string | URL): string {
  const url = typeof rawUrl === 'string'
    ? new URL(rawUrl, `${API_BASE_URL}/`)
    : new URL(rawUrl.toString())
  if (url.origin !== new URL(API_BASE_URL).origin) throw new Error('媒体地址不属于本地引擎')
  const token = mediaToken || apiAuthToken
  if (token) {
    url.searchParams.set('api_token', token)
  }
  return url.toString()
}

export function rememberApiAddress(host: string, port: number): void {
  const browserHost = host === '127.0.0.1' || host === 'localhost' ? host : window.location.hostname
  localStorage.setItem('tube_api_base_url', `http://${browserHost}:${port}/api`)
}

apiClient.interceptors.request.use((config) => {
  if (apiAuthToken) {
    config.headers = config.headers || {}
    config.headers.Authorization = `Bearer ${apiAuthToken}`
  }
  return config
})

apiClient.interceptors.response.use(undefined, (error) => {
  return Promise.reject(toApiError(error))
})

export function unwrap<T>(response: { data: ApiEnvelope<T> }): T {
  if (!response.data.success) {
    throw new ApiError(response.data.error || '请求失败', { code: response.data.code })
  }
  if (response.data.data === undefined) {
    throw new Error('服务器返回了空数据')
  }
  return response.data.data
}
