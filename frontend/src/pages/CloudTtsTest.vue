<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { checkNarration, createNarrationTest, listNarrationTests, narrationAudioUrl, narrationSubtitleUrl,
  type NarrationReadiness, type NarrationTest } from '../api/cloudTts'
import { listShotImageConnections, type ShotImageConnection } from '../api/shotBooks'
import { listVoices, type VoiceProfile } from '../api/voices'
import { listCloudGPUInstances, type CloudGPUInstance } from '../api/cloudGpu'

const connections = ref<ShotImageConnection[]>([])
const managedInstances = ref<CloudGPUInstance[]>([])
const voices = ref<VoiceProfile[]>([])
const tasks = ref<NarrationTest[]>([])
const connectionPort = ref<number>()
const localPort = ref(18191)
const voiceId = ref('')
const text = ref('')
const requireGpu = ref(true)
const align = ref(true)
const readiness = ref<NarrationReadiness>()
const checking = ref(false)
const submitting = ref(false)
const loading = ref(false)
const refreshing = ref(false)
const setupError = ref('')
const actionError = ref('')
const historyError = ref('')
const newest = ref('')
let request: { signature: string; id: string } | undefined
let disposed = false
let timer: ReturnType<typeof setTimeout> | undefined

const statusLabels: Record<string, string> = {
  queued: '等待提交', submitting: '正在提交', remote: '等待云端结果', downloading: '正在下载',
  succeeded: '已归档', failed: '失败', submission_unknown: '待核对云端任务',
}
const engineName = (voice: VoiceProfile) => voice.tts_engine === 'index_tts' ? 'IndexTTS' : 'CosyVoice2'
const selectedVoice = computed(() => voices.value.find(voice => voice.id === voiceId.value))
const managed = computed(() => managedInstances.value.find(row => row.visual_port === connectionPort.value))
const connection = computed(() => ({
  connection_port: connectionPort.value || 0,
  local_port: managed.value?.narration_local_port ?? localPort.value,
}))
const validPorts = computed(() => connection.value.connection_port > 0 &&
  Number.isInteger(connection.value.local_port) && connection.value.local_port >= 1024 && connection.value.local_port <= 65535)
const engineReady = computed(() => selectedVoice.value &&
  readiness.value?.engines[engineName(selectedVoice.value)])
const canSubmit = computed(() => validPorts.value && engineReady.value && !!text.value.trim() &&
  (!requireGpu.value || readiness.value?.cuda_visible) &&
  (!align.value || readiness.value?.alignment) && !checking.value && !submitting.value)

watch(connection, () => {
  readiness.value = undefined
  actionError.value = ''
})

async function loadSetup() {
  loading.value = true
  setupError.value = ''
  try {
    const [allConnections, allVoices, instances] = await Promise.all([listShotImageConnections(), listVoices(), listCloudGPUInstances()])
    connections.value = allConnections.filter(row => row.ssh_host && row.ssh_user)
    managedInstances.value = instances
    voices.value = allVoices.filter(voice =>
      (voice.tts_engine === 'index_tts' && voice.language === 'zh-CN') ||
      (voice.tts_engine === 'cosyvoice' && voice.language === 'yue-HK'))
    if (!connections.value.some(row => row.port === connectionPort.value)) {
      connectionPort.value = connections.value.length === 1 ? connections.value[0]?.port : undefined
    }
    if (!voices.value.some(voice => voice.id === voiceId.value)) voiceId.value = ''
  } catch (error) {
    setupError.value = error instanceof Error ? error.message : '无法读取 SSH 连接和音色。'
  } finally {
    loading.value = false
  }
}

async function refresh() {
  if (refreshing.value) return
  refreshing.value = true
  try {
    tasks.value = await listNarrationTests()
    historyError.value = ''
  } catch (error) {
    historyError.value = error instanceof Error ? error.message : '无法刷新测试记录。'
  } finally {
    refreshing.value = false
  }
}

async function poll() {
  await refresh()
  if (!disposed) timer = setTimeout(() => void poll(), 3000)
}

async function check() {
  if (!validPorts.value || checking.value || submitting.value) return
  const selected = connection.value
  checking.value = true
  actionError.value = ''
  readiness.value = undefined
  try {
    readiness.value = await checkNarration(selected)
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '无法检测云端配音连接。'
  } finally {
    checking.value = false
  }
}

async function submit() {
  if (!canSubmit.value) return
  const input = { ...connection.value, voice_id: voiceId.value, text: text.value.trim(),
    require_gpu: requireGpu.value, align: align.value }
  const signature = JSON.stringify(input)
  if (request?.signature !== signature) request = { signature, id: crypto.randomUUID() }
  submitting.value = true
  actionError.value = ''
  try {
    const task = await createNarrationTest({ ...input, request_id: request.id })
    newest.value = task.id
    tasks.value = [task, ...tasks.value.filter(entry => entry.id !== task.id)]
    request = undefined
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : '提交失败。'
  } finally {
    submitting.value = false
  }
}

function pauseOtherAudio(event: Event) {
  const audio = event.currentTarget
  for (const player of document.querySelectorAll<HTMLAudioElement>('.narration-record audio')) {
    if (player !== audio) player.pause()
  }
}

onMounted(() => {
  void loadSetup()
  void poll()
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})
</script>

<template>
  <div class="narration-page">
    <header><h1>云配音</h1></header>
    <form class="test-panel" @submit.prevent="submit">
      <section aria-labelledby="narration-connection">
        <h2 id="narration-connection">配音连接</h2>
        <p v-if="setupError" role="alert">{{ setupError }} <button type="button" @click="loadSetup">重试</button></p>
        <p v-else-if="loading" role="status">正在读取连接和音色…</p>
        <p v-else-if="!connections.length">请先在 <RouterLink to="/settings/cloud-gpu#comfyui">云 GPU 平台</RouterLink> 保存一条应用内 SSH 连接。</p>
        <div class="test-fields">
          <label>SSH 连接
            <select v-model="connectionPort" :disabled="checking || submitting">
              <option :value="undefined">选择连接</option>
              <option v-for="row in connections" :key="row.port" :value="row.port">
                {{ row.ssh_user }}@{{ row.ssh_host }}:{{ row.ssh_port }}（已有转发 {{ row.port }}）
              </option>
            </select>
          </label>
          <label>本地配音转发端口
            <input v-if="managed" :value="managed.narration_local_port" type="number" readonly>
            <input v-else v-model.number="localPort" type="number" min="1024" max="65535" :disabled="checking || submitting">
          </label>
        </div>
        <div class="test-actions">
          <button type="button" :disabled="!validPorts || checking || submitting" @click="check">
            {{ checking ? '正在检测…' : '检测配音连接' }}
          </button>
          <span>远端配音端口 {{ managed?.narration_remote_port ?? 8191 }}</span>
        </div>
        <p v-if="readiness" role="status">
          实例设备 {{ readiness.devices.join('、') || '未报告' }}。
          就绪引擎 {{ Object.keys(readiness.engines).filter(key => readiness?.engines[key]).join('、') || '无' }}。
          强制对齐{{ readiness.alignment ? '可用' : '未就绪' }}。
        </p>
        <p v-if="readiness && requireGpu && !readiness.cuda_visible" role="alert">当前独立实例未报告 CUDA 设备。</p>
      </section>

      <section aria-labelledby="narration-input">
        <h2 id="narration-input">生成配音</h2>
        <label>音色
          <select v-model="voiceId" :disabled="submitting" required>
            <option value="">选择兼容音色</option>
            <option v-for="voice in voices" :key="voice.id" :value="voice.id">
              {{ voice.name }} · {{ voice.language === 'yue-HK' ? '粤语' : '普通话' }} · {{ engineName(voice) }}
            </option>
          </select>
        </label>
        <p v-if="!loading && !setupError && !voices.length">请先在 <RouterLink to="/voices">音色中心</RouterLink> 创建普通话 IndexTTS 或粤语 CosyVoice 音色。</p>
        <p v-if="readiness && selectedVoice && !engineReady" role="alert">所选音色的引擎尚未就绪。</p>
        <label>测试稿件（最多 300 字符）
          <textarea v-model="text" maxlength="300" rows="4" required :disabled="submitting" />
        </label>
        <div class="test-actions">
          <label class="check"><input v-model="requireGpu" type="checkbox" :disabled="submitting"> 要求实际使用 GPU</label>
          <label class="check"><input v-model="align" type="checkbox" :disabled="submitting"> 同时生成 SRT</label>
        </div>
        <p v-if="align && readiness && !readiness.alignment" role="status">
          云端强制对齐未就绪。可关闭「同时生成 SRT」后单独生成 WAV。
        </p>
        <p id="upload-note">提交时会上传测试稿件和所选音色的参考音频。粤语音色同时上传参考原稿。</p>
        <button class="submit" type="submit" :disabled="!canSubmit" aria-describedby="upload-note">
          {{ submitting ? '正在提交…' : '提交云端测试' }}
        </button>
        <p v-if="actionError" role="alert">{{ actionError }}</p>
        <p v-if="newest" role="status">已创建测试 {{ newest }}。</p>
      </section>
    </form>

    <section class="test-panel" aria-labelledby="narration-history">
      <div class="test-heading">
        <h2 id="narration-history">测试记录</h2>
        <button type="button" :disabled="refreshing" @click="refresh">刷新</button>
      </div>
      <p v-if="historyError" role="alert">{{ historyError }}</p>
      <p v-if="!tasks.length && !refreshing && !historyError">暂无测试记录。</p>
      <article v-for="task in tasks" :key="task.id" class="narration-record">
        <div class="test-heading">
          <strong>{{ task.voice_name }} · {{ task.engine }}</strong>
          <span>{{ statusLabels[task.status] || task.status }}</span>
        </div>
        <p class="transcript">{{ task.text }}</p>
        <p class="metadata">
          {{ new Date(task.created_at * 1000).toLocaleString() }} · {{ task.id }}
          <template v-if="task.device"> · {{ task.device }}</template>
          <template v-if="task.duration !== null"> · 音频 {{ task.duration.toFixed(2) }} 秒</template>
          <template v-if="task.status === 'succeeded'"> · 任务用时 {{ Math.round(task.updated_at - task.created_at) }} 秒</template>
        </p>
        <p v-if="task.prompt_id" class="metadata">远端任务 {{ task.prompt_id }}</p>
        <p v-if="task.error" role="status">{{ task.error }}</p>
        <div v-if="task.status === 'succeeded'" class="test-actions">
          <audio controls preload="none" :src="narrationAudioUrl(task.id)" @play="pauseOtherAudio" />
          <a :href="narrationAudioUrl(task.id, true)">下载 WAV</a>
          <a v-if="task.has_srt" :href="narrationSubtitleUrl(task.id)">下载 SRT</a>
        </div>
        <details v-if="task.alignment.length">
          <summary>查看对齐时间戳</summary>
          <ul>
            <li v-for="(item, index) in task.alignment" :key="index">
              {{ item.start_time.toFixed(2) }}–{{ item.end_time.toFixed(2) }} 秒 · {{ item.text }}
            </li>
          </ul>
        </details>
      </article>
    </section>
  </div>
</template>

<style scoped>
.narration-page { display: grid; gap: 1.25rem; max-width: 66rem; margin-inline: auto; padding: 1.5rem; }
h1, h2, p { margin: 0; }
h2 { font-size: 1.125rem; }
.test-panel { display: grid; gap: 1.25rem; padding: 1.25rem; border: 1px solid var(--taf-border, #d4d4d8); border-radius: .75rem; }
.test-panel section { display: grid; gap: .75rem; }
.test-panel section + section { border-top: 1px solid var(--taf-border, #d4d4d8); padding-top: 1rem; }
.test-fields { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); gap: .75rem; }
label { display: grid; gap: .25rem; }
select, input[type="number"], textarea { width: 100%; }
textarea { resize: vertical; }
.test-actions, .test-heading { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem; }
.test-heading { justify-content: space-between; }
.check { display: flex; align-items: center; }
.submit { justify-self: start; }
.narration-record { display: grid; gap: .6rem; padding-block: .85rem; border-top: 1px solid var(--taf-border, #d4d4d8); }
.transcript { white-space: pre-wrap; overflow-wrap: anywhere; }
.metadata { font-size: .875rem; overflow-wrap: anywhere; }
audio { max-width: 100%; }
@media (max-width: 600px) {
  .narration-page { padding: .75rem; }
  .test-fields { grid-template-columns: 1fr; }
}
</style>
