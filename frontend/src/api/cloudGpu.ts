import { apiClient, unwrap } from './client'

export interface CloudGPUConfig {
  compute_connection_id: string
  instance_id: string
  gpu_uuid: string
  narration_local_port: number
  narration_remote_port: number
}

export interface CloudGPUInstance extends CloudGPUConfig {
  visual_port: number
  owner: '' | 'visual' | 'narration'
  switching: boolean
  power_state: string
  message: string
}

export interface CloudGPUCapabilities {
  visual: string
  narration: { engines: Record<string, boolean>; alignment: boolean }
  vram_used_mib: number
}

const base = '/cloud-gpu-instances'

export async function listCloudGPUInstances(): Promise<CloudGPUInstance[]> {
  return unwrap(await apiClient.get(base))
}

export async function saveCloudGPUInstance(port: number, config: CloudGPUConfig): Promise<CloudGPUInstance> {
  return unwrap(await apiClient.put(`${base}/${port}`, config, { timeout: 45000 }))
}

export async function checkCloudGPUInstance(port: number): Promise<CloudGPUCapabilities> {
  return unwrap(await apiClient.post(`${base}/${port}/check`, undefined, { timeout: 60000 }))
}

export async function resumeCloudGPUInstance(port: number): Promise<CloudGPUInstance> {
  return unwrap(await apiClient.post(`${base}/${port}/resume`, undefined, { timeout: 90000 }))
}
