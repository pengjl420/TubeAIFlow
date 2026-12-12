import { apiClient, unwrap } from './client'

export type Quality = 480 | 720 | 1080
export type DownloadStatus = 'queued' | 'running' | 'cancelling' | 'cancelled' | 'completed' | 'failed' | 'interrupted'
export type DownloadStage = 'preparing' | 'downloading' | 'merging' | 'verifying'

export interface DownloadTask {
  id: string
  video_id: string
  title: string | null
  quality: Quality
  status: DownloadStatus
  stage: DownloadStage | null
  progress: number | null
  width: number | null
  height: number | null
  error: string | null
  output_path: string | null
  created_at: string
  started_at: string | null
  completed_at: string | null
  elapsed_seconds: number | null
}

export interface ToolPaths {
  yt_dlp_path: string
  deno_path: string
}

export interface DownloadTools extends ToolPaths {
  firefox_session: boolean
  yt_dlp_version: string | null
  deno_version: string | null
  error: string | null
}

const endpoint = '/tools/youtube-downloads'

export async function getDownloadTools() {
  return unwrap<DownloadTools>(await apiClient.get(`${endpoint}/tools`))
}

export async function saveDownloadTools(paths: ToolPaths) {
  return unwrap<DownloadTools>(await apiClient.put(`${endpoint}/tools`, paths))
}

export async function saveFirefoxSession(enabled: boolean) {
  return unwrap<boolean>(await apiClient.put(`${endpoint}/browser-session`, { enabled }))
}

export async function listDownloads() {
  return unwrap<DownloadTask[]>(await apiClient.get(`${endpoint}/tasks`))
}

export async function createDownloads(urls: string[], quality: Quality) {
  return unwrap<DownloadTask[]>(await apiClient.post(`${endpoint}/tasks/batch`, { urls, quality }))
}

export async function changeDownload(id: string, action: 'cancel' | 'retry') {
  return unwrap<DownloadTask>(await apiClient.post(`${endpoint}/tasks/${id}/${action}`))
}

export async function openDownloadFolder(id: string) {
  unwrap<boolean>(await apiClient.post(`${endpoint}/tasks/${id}/open-folder`))
}
