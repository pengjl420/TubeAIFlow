<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { checkCloudGPUInstance, listCloudGPUInstances, resumeCloudGPUInstance, saveCloudGPUInstance,
  type CloudGPUCapabilities, type CloudGPUInstance } from '../api/cloudGpu'
import { listShotImageConnections, type ShotImageConnection } from '../api/shotBooks'

const props = defineProps<{ resources: { connection: { id: string; name: string }; instance_id: string; name: string }[] }>()
const bindings = ref<CloudGPUInstance[]>([])
const connections = ref<ShotImageConnection[]>([])
const visualPort = ref<number>()
const selectedInstance = ref('')
const gpuUuid = ref('')
const remotePort = ref(8191)
const localPort = ref(18191)
const busy = ref(false)
const error = ref('')
const message = ref('')
const capabilities = ref<CloudGPUCapabilities>()
const saved = computed(() => bindings.value.find(row => row.visual_port === visualPort.value))
const resourceKeys = computed(() => props.resources.map(row => `${row.connection.id}:${row.instance_id}`))

function selectVisual() {
  const row = saved.value
  selectedInstance.value = row ? `${row.compute_connection_id}:${row.instance_id}` : ''
  gpuUuid.value = row?.gpu_uuid || ''
  localPort.value = row?.narration_local_port ?? 18191
  remotePort.value = row?.narration_remote_port ?? 8191
  capabilities.value = undefined
  message.value = ''
  error.value = ''
}

function replaceBinding(row: CloudGPUInstance) {
  bindings.value = [...bindings.value.filter(item => item.visual_port !== row.visual_port), row]
}

async function run(action: () => Promise<void>) {
  busy.value = true
  error.value = ''
  try { await action() }
  catch (err) { error.value = err instanceof Error ? err.message : '操作失败' }
  finally { busy.value = false }
}

async function refresh() {
  await run(async () => {
    const [all, rows] = await Promise.all([listShotImageConnections(), listCloudGPUInstances()])
    connections.value = all.filter(row => row.ssh_host && row.ssh_user)
    bindings.value = rows
    if (!connections.value.some(connection => connection.port === visualPort.value)) {
      visualPort.value = rows[0]?.visual_port ?? connections.value[0]?.port
      selectVisual()
    }
  })
}

async function save() {
  const resource = props.resources[resourceKeys.value.indexOf(selectedInstance.value)]
  const previous = saved.value
  const id = resource?.instance_id ?? previous?.instance_id
  const connectionId = resource?.connection.id ?? previous?.compute_connection_id
  if (!visualPort.value || !id || !connectionId) return
  await run(async () => {
    const result = await saveCloudGPUInstance(visualPort.value!, {
      compute_connection_id: connectionId, instance_id: id, gpu_uuid: gpuUuid.value.trim(),
      narration_local_port: localPort.value, narration_remote_port: remotePort.value,
    })
    replaceBinding(result)
    capabilities.value = undefined
    message.value = '实例调度配置已保存。'
  })
}

async function check() {
  if (!saved.value) return
  await run(async () => {
    capabilities.value = undefined
    capabilities.value = await checkCloudGPUInstance(saved.value!.visual_port)
    bindings.value = await listCloudGPUInstances()
  })
}

async function resume() {
  const row = saved.value
  if (!row) return
  await run(async () => {
    replaceBinding(await resumeCloudGPUInstance(row.visual_port))
    message.value = '实例调度已恢复。'
  })
}

onMounted(refresh)
</script>

<template>
  <section id="gpu-dispatch" class="dispatch-card" aria-labelledby="gpu-dispatch-title">
    <header><h2 id="gpu-dispatch-title">GPU 实例与调度</h2><button type="button" :disabled="busy" @click="refresh">刷新状态</button></header>
    <p v-if="!connections.length && !busy">请先保存图视频的应用内 SSH 连接。</p>
    <form v-else @submit.prevent="save">
      <div class="fields">
        <label>图视频 SSH 连接<select v-model="visualPort" :disabled="busy" @change="selectVisual">
          <option v-for="row in connections" :key="row.port" :value="row.port">{{ row.ssh_host }} · 本地 {{ row.port }} · 云端 {{ row.remote_port }}</option>
        </select></label>
        <label>云 GPU 实例<select v-model="selectedInstance" :disabled="busy" required>
          <option value="" disabled>选择实例</option>
          <option v-if="saved && !resourceKeys.includes(`${saved.compute_connection_id}:${saved.instance_id}`)" :value="`${saved.compute_connection_id}:${saved.instance_id}`">{{ saved.instance_id }}（已保存）</option>
          <option v-for="(row, index) in resources" :key="resourceKeys[index]" :value="resourceKeys[index]">{{ row.name || row.instance_id }} · {{ row.connection.name }}</option>
        </select></label>
        <label>物理 GPU UUID<input v-model="gpuUuid" type="text" placeholder="GPU-…" :disabled="busy" required></label>
        <label>配音本地端口<input v-model.number="localPort" type="number" min="1024" max="65535" :disabled="busy" required></label>
        <label>配音云端端口<input v-model.number="remotePort" type="number" min="1024" max="65535" :disabled="busy" required></label>
      </div>
      <div class="actions">
        <button type="submit" :disabled="busy || !visualPort || !selectedInstance">保存调度配置</button>
        <button type="button" :disabled="busy || !saved" @click="check">检测两项服务</button>
        <button v-if="saved?.power_state" type="button" :disabled="busy" @click="resume">核对并恢复调度</button>
      </div>
    </form>
    <p v-if="saved" role="status">{{ saved.power_state ? 'GPU 提交已暂停' : saved.switching ? '正在切换' : saved.owner === 'visual' ? '图视频占用' : saved.owner === 'narration' ? '配音占用' : '等待任务' }}<template v-if="saved.message"> · {{ saved.message }}</template></p>
    <p v-if="capabilities" role="status">图视频 {{ capabilities.visual }} · 配音 {{ Object.entries(capabilities.narration.engines).filter(([, ready]) => ready).map(([name]) => name).join('、') || '引擎待就绪' }} · 强制对齐 {{ capabilities.narration.alignment ? '就绪' : '待就绪' }} · 已用显存 {{ capabilities.vram_used_mib }} MiB</p>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.dispatch-card { padding: 16px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
header, .actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
header { justify-content: space-between; }
header h2 { margin: 0; font-size: 17px; }
.fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: 10px; margin: 14px 0; }
label { display: grid; gap: 5px; font-size: 13px; }
input, select { width: 100%; min-width: 0; }
p { margin: 10px 0 0; }
[role='alert'] { color: var(--danger); }
</style>
