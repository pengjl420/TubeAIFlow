import { apiClient, unwrap } from './client'
import type { VoiceGenerationTask } from './voiceGeneration'

const plansPath = '/tools/voice-generation/plans'

export interface VideoPlanSummary {
  id: string
  title: string
  task_id: string | null
  voice_profile_name?: string
  tts_engine?: string
  language?: string
  output_filename?: string
}

export interface VideoPlanInput {
  title: string
  english_mode?: "auto" | "lines"
  original_transcript: string
  voice_profile_id: string
  channel_id?: string | null
  output_filename: string
  cloud_port?: number
  track_production?: boolean
  release_date?: string | null
}

export interface TranscriptPreview {
  enforce_segment_limits: boolean
  segments: { text: string, character_count: number, word_count?: number | null }[]
}

export async function previewTranscript(transcript: string, signal: AbortSignal, englishMode: 'auto' | 'lines') {
  return unwrap<TranscriptPreview>(await apiClient.post(
    `${plansPath}/preview`, { original_transcript: transcript, english_mode: englishMode }, { signal },
  ))
}

export async function listVideoPlans() {
  return unwrap<VideoPlanSummary[]>(await apiClient.get(plansPath))
}

export async function createPlanAndGenerateAudio(input: VideoPlanInput) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`${plansPath}/tts`, input))
}

export async function generatePlanAudio(planId: string, cloudPort?: number, trackProduction = true, releaseDate?: string | null) {
  return unwrap<VoiceGenerationTask>(await apiClient.post(`${plansPath}/${planId}/tts`, {
    cloud_port: cloudPort, track_production: trackProduction, release_date: releaseDate,
  }))
}
