<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  checkShotImageConnection, createShotImageJob, listShotImageJobs, listShotImageConnections, shotImageUrl,
  updateShotImageJob, type ShotImageConnection, type ShotImageJob,
} from '../../api/shotBooks'

const props = defineProps<{ bookId: string; shotId: string; disabled: boolean; referenceCount: number }>()
const port = ref(8189)
const connections = ref<ShotImageConnection[]>([])
const ports = computed(() => connections.value.map(connection => connection.port))
const managed = ref(true)
const sshAuth = ref<ShotImageConnection['ssh_auth']>('key')
const sshPassword = ref('')
const host = ref('')
const user = ref('')
const sshPort = ref(22)
const remotePort = ref(8188)
const token = ref('')
const hasSavedPassword = computed(() => connections.value.some(connection =>
  connection.port === port.value && connection.ssh_auth === 'password'))
const connectionMessage = ref('')
const workflowSource = ref<'flux-klein' | 'custom'>('flux-klein')
const workflowFile = ref<File>()
const positiveNode = ref('')
const negativeNode = ref('')
const outputNode = ref('')
const jobs = ref<ShotImageJob[]>([])
const error = ref('')
const refreshError = ref('')
const busy = ref(false)
const checking = ref(false)
const ready = ref(false)
const labels: Record<string, string> = {
  pending: '本地排队', submitting: '正在提交', remote: '等待云端结果', downloading: '正在归档',
  succeeded: '已归档', failed: '失败', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束',
}
const active = computed(() => jobs.value.some(job => !['succeeded', 'failed', 'closed'].includes(job.status)))
let requestId: string | undefined
let timer: number | undefined
let disposed = false
let refreshSequence = 0

function loadConnection() {
  const saved = connections.value.find(connection => connection.port === port.value)
  if (!saved) return
  managed.value = !!saved.ssh_host
  sshAuth.value = saved.ssh_auth
  host.value = saved.ssh_host
  user.value = saved.ssh_user
  sshPort.value = saved.ssh_port
  remotePort.value = saved.remote_port
}

watch(port, () => {
  sshPassword.value = ''
  loadConnection()
})

async function refreshJobs() {
  const current = ++refreshSequence
  try {
    const result = await listShotImageJobs(props.bookId, props.shotId)
    if (disposed || current !== refreshSequence) return
    jobs.value = result
    ready.value = true
    refreshError.value = ''
  } catch (reason) {
    if (!disposed && current === refreshSequence) refreshError.value = (reason as Error).message
  }
}

async function poll() {
  await refreshJobs()
  if (!disposed) timer = window.setTimeout(() => void poll(), 3000)
}

onMounted(() => {
  void poll()
  void listShotImageConnections().then(result => {
    if (disposed) return
    connections.value = result
    if (result.length && !ports.value.includes(port.value)) port.value = result[0].port
    loadConnection()
  }).catch(reason => { if (!disposed) error.value = (reason as Error).message })
})

onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(timer)
})

async function check() {
  const connection = { port: port.value, ssh_host: managed.value ? host.value : '',
    ssh_user: managed.value ? user.value : '', ssh_port: sshPort.value, remote_port: remotePort.value,
    ssh_auth: managed.value ? sshAuth.value : 'key' as const }
  const password = connection.ssh_auth === 'password' ? sshPassword.value : ''
  const value = token.value
  sshPassword.value = ''
  token.value = ''
  checking.value = true
  connectionMessage.value = ''
  error.value = ''
  try {
    const { devices } = await checkShotImageConnection(connection, value, password)
    connections.value = [...connections.value.filter(saved => saved.port !== connection.port), connection]
    connectionMessage.value = devices.length
      ? `端口 ${connection.port} 已连接 · ${devices.join('、')}` : `端口 ${connection.port} 已连接`
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    checking.value = false
  }
}

async function submit() {
  if (busy.value || props.disabled || active.value || !ready.value || !ports.value.includes(port.value)) return
  busy.value = true
  error.value = ''
  try {
    const input = { port: port.value, request_id: requestId ||= crypto.randomUUID() }
    if (workflowSource.value === 'custom') {
      const file = workflowFile.value
      if (!file || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 API 工作流 JSON。')
      await createShotImageJob(props.bookId, props.shotId, {
        ...input, positive_node: positiveNode.value, negative_node: negativeNode.value,
        output_node: outputNode.value, workflow: await file.text(),
      })
    } else {
      await createShotImageJob(props.bookId, props.shotId, input)
    }
    requestId = undefined
    ready.value = false
    await refreshJobs()
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    busy.value = false
  }
}

async function update(job: ShotImageJob, action: 'resume' | 'resolve-unknown') {
  if (busy.value) return
  if (action === 'resolve-unknown' &&
    !window.confirm('请先确认云端队列中此任务已结束或未接收。人工结束只更新本地状态。')) return
  busy.value = true
  error.value = ''
  try {
    await updateShotImageJob(props.bookId, props.shotId, job.id, action)
    ready.value = false
    await refreshJobs()
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="cloud">
    <h3>云 GPU 出图</h3>
    <details :open="!ports.length">
      <summary>SSH 隧道连接</summary>
      <form @submit.prevent="check">
        <label>隧道模式
          <select v-model="managed" :disabled="checking">
            <option :value="true">应用内 SSH</option>
            <option :value="false">已有本地 SSH 隧道</option>
          </select>
        </label>
        <template v-if="managed">
          <p>使用实例提供的 SSH 地址和端口。首次连接前请在终端核对并信任云实例的主机指纹。</p>
          <div class="nodes">
            <label>SSH 主机<input v-model.trim="host" required :disabled="checking"></label>
            <label>SSH 用户<input v-model.trim="user" required :disabled="checking"></label>
            <label>SSH 端口<input v-model.number="sshPort" type="number" min="1" max="65535" required :disabled="checking"></label>
            <label>远端 ComfyUI 端口<input v-model.number="remotePort" type="number" min="1" max="65535" required :disabled="checking"></label>
          </div>
          <label>SSH 认证方式
            <select v-model="sshAuth" :disabled="checking">
              <option value="key">密钥或 ssh-agent</option>
              <option value="password">SSH 登录密码</option>
            </select>
          </label>
          <label v-if="sshAuth === 'password'">SSH 登录密码
            <input v-model="sshPassword" type="password" autocomplete="new-password" maxlength="4096"
              :placeholder="hasSavedPassword ? '留空时使用已保存的 SSH 密码' : '填写云 GPU 的 SSH 登录密码'"
              :required="!hasSavedPassword" :disabled="checking">
          </label>
        </template>
        <p v-else>填写现有转发绑定在 127.0.0.1 的端口。恢复任务时请保持端口对应同一云实例。</p>
        <label>本地 SSH 转发端口
          <input v-model.number="port" type="number" list="saved-comfy-ports" min="1024" max="65535" required :disabled="checking">
          <datalist id="saved-comfy-ports"><option v-for="saved in ports" :key="saved" :value="saved" /></datalist>
        </label>
        <label>ComfyUI Bearer Token
          <input v-model="token" type="password" autocomplete="off" placeholder="留空时使用已保存的 Token" :disabled="checking">
        </label>
        <button :disabled="checking">{{ checking ? '检查中…' : '检查连接并保存凭证' }}</button>
        <p v-if="connectionMessage" role="status">{{ connectionMessage }}</p>
      </form>
    </details>

    <form @submit.prevent="submit">
      <label>API 工作流
        <select v-model="workflowSource">
          <option value="flux-klein">FLUX.3 Klein · 16:9 横屏（1280 × 720）</option>
          <option value="custom">自定义 API 工作流</option>
        </select>
      </label>
      <p v-if="workflowSource === 'flux-klein'">新生成的图片为 1280 × 720。归档图片下方显示实际尺寸。</p>
      <template v-if="workflowSource === 'custom'">
        <label>API 工作流 JSON
          <input type="file" accept=".json,application/json" required @change="workflowFile = ($event.target as HTMLInputElement).files?.[0]">
        </label>
        <div class="nodes">
          <label>正向文本节点 ID<input v-model.trim="positiveNode" required></label>
          <label>负向文本节点 ID（可选）<input v-model.trim="negativeNode"></label>
          <label>正式输出节点 ID<input v-model.trim="outputNode" required></label>
        </div>
        <p>如需 16:9 横屏，请在自定义工作流中设置输出尺寸。</p>
      </template>
      <p v-if="referenceCount">此镜有 {{ referenceCount }} 个参考资产，需在云端工作流中配置对应图片。</p>
      <p v-if="disabled">请先保存镜头修改。</p>
      <button class="shot-primary" :disabled="busy || disabled || active || !ready || !ports.includes(port)">生成当前镜头图片</button>
    </form>

    <p v-if="error || refreshError" role="alert">{{ error || refreshError }}</p>
    <article v-for="job in jobs" :key="job.id" class="job">
      <strong>{{ labels[job.status] || job.status }}</strong>
      <small v-if="job.prompt_id">云端 ID {{ job.prompt_id }}</small>
      <p v-if="job.error">{{ job.error }}</p>
      <button v-if="['waiting_remote', 'waiting_download'].includes(job.status)"
        :disabled="busy" @click="update(job, 'resume')">{{ job.status === 'waiting_remote' ? '恢复查询' : '恢复下载' }}</button>
      <button v-if="['submission_unknown', 'waiting_remote'].includes(job.status)"
        :disabled="busy" @click="update(job, 'resolve-unknown')">核对后结束本地任务</button>
      <div v-if="job.images.length" class="previews">
        <a v-for="image in job.images" :key="image.filename"
          :href="shotImageUrl(bookId, shotId, job.id, image.filename)" target="_blank" rel="noopener">
          <img :src="shotImageUrl(bookId, shotId, job.id, image.filename)" :alt="`镜头 ${shotId} 生成图片`" loading="lazy">
          <small>{{ image.width }} × {{ image.height }}</small>
        </a>
      </div>
    </article>
  </section>
</template>

<style scoped>
.cloud,.job{border-top:1px solid #e1e6ed;padding-top:14px;margin-top:16px}
.cloud h3{margin:0 0 12px}
.cloud label{display:grid;gap:5px;margin:10px 0}
.cloud input,.cloud select{width:100%;min-width:0;padding:8px;border:1px solid #cdd5e1;border-radius:6px}
.cloud p{white-space:pre-wrap;overflow-wrap:anywhere}
.cloud [role="alert"]{color:#a12129}
.nodes,.previews{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:9px}
.previews img{display:block;width:100%;aspect-ratio:16 / 9;object-fit:contain;background:#f2f5f9;border-radius:6px}
.job>small{display:block;overflow-wrap:anywhere}
.job button{margin-right:8px}
</style>
