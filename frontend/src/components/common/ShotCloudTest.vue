<script setup lang="ts">
import { Clapperboard as ClapperboardIcon, Cloud, Image, Video } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ShotImageWorkflowPicker from './ShotImageWorkflowPicker.vue'
import {
  checkShotImageConnection, createShotImageJob, createShotVideoJob, listShotImageJobs, listShotImageConnections,
  listComfyWorkflows, previewComfyVideoWorkflow, saveShotVideoWorkflow, selectComfyVideoWorkflow,
  shotImageUrl, shotVideoUrl, updateShotImageJob, type Reference, type ShotImageConnection,
  type SavedImageWorkflow, type ShotImageJob, type VideoWorkflowPreview,
} from '../../api/shotBooks'

const props = defineProps<{
  bookId: string; shotId: string; disabled: boolean; references?: Reference[]; asset?: boolean
  configurationOnly?: boolean; configuredPort?: number; visible?: boolean
}>()
const emit = defineEmits<{ 'references-changed': []; 'workflow-configured': [port: number] }>()
const skipped = ref<string[]>([])
const missing = computed(() => (props.references || []).filter(item => item.required && item.image_status === 'missing'))
const used = computed(() => (props.references || []).filter(item =>
  item.required || (item.image_status !== 'missing' && !skipped.value.includes(item.asset_id))))
const referenceNodes = ref<Record<string, string>>({})
const port = ref(props.configuredPort || 8189)
const portListId = props.configurationOnly ? 'batch-comfy-ports' : 'saved-comfy-ports'
watch(() => props.configuredPort, next => { if (next) port.value = next })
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
const workflowSource = ref<'saved' | 'custom'>('saved')
const workflowFile = ref<File>()
const positiveNode = ref('')
const negativeNode = ref('')
const outputNode = ref('')
const videoFile = ref<File>()
const videoInputNode = ref('')
const videoPromptNode = ref('')
const videoOutputNode = ref('')
const videoDurationNode = ref('')
const savingVideoWorkflow = ref(false)
const savedConnection = computed(() => connections.value.find(connection => connection.port === port.value))
const usesTextReferences = computed(() => workflowSource.value === 'saved'
  ? !!savedConnection.value?.image_workflow_path &&
    used.value.length > (savedConnection.value.image_dynamic_reference_capacity || savedConnection.value.image_reference_nodes?.length || 0)
  : !!(positiveNode.value || outputNode.value) && used.value.some(item => !referenceNodes.value[item.asset_id]))
const imageBlock = computed(() => workflowSource.value === 'saved' && !savedConnection.value?.image_workflow_path
  ? '请先从 ComfyUI 选择图片生成工作流。' : '')
const videoConfigured = computed(() => !!savedConnection.value?.video_configured)
const videoWorkflowOpen = ref(false)
const remoteWorkflows = ref<string[]>([])
const savedVideoPath = computed(() => savedConnection.value?.video_workflow_path || '')
const remotePath = ref('')
const remotePreview = ref<VideoWorkflowPreview>()
const remoteOutput = ref('')
const remoteInput = ref('')
const remotePrompt = ref('')
const remoteDuration = ref('')
const remoteError = ref('')
const loadingWorkflows = ref(false)
const loadingPreview = ref(false)
const remoteMapping = computed(() => remotePreview.value?.outputs.find(output => output.id === remoteOutput.value))
let catalogRequest = 0
let previewRequest = 0
const jobs = ref<ShotImageJob[]>([])
const error = ref('')
const refreshError = ref('')
const busy = ref(false)
const checking = ref(false)
const ready = ref(false)
const labels: Record<string, string> = {
  waiting_references: '正在准备参考图', pending: '本地排队', submitting: '正在提交',
  remote: '等待云端结果', downloading: '正在归档',
  succeeded: '已归档', failed: '失败', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束', batch_skipped: '批量已停止',
}
const active = computed(() => jobs.value.some(job => !['succeeded', 'failed', 'closed', 'batch_skipped'].includes(job.status)))
const currentImage = computed(() => jobs.value.find(job => job.status === 'succeeded' && job.images.length))
const currentVideo = computed(() => jobs.value.find(job => job.status === 'succeeded' && job.videos.length))
const canSubmit = computed(() => !busy.value && !props.disabled && !active.value && ready.value &&
  !refreshError.value && !savingVideoWorkflow.value && ports.value.includes(port.value))
const requestIds: Partial<Record<'sequence' | 'image' | 'video', string>> = {}
let timer: number | undefined
let disposed = false
let refreshSequence = 0
let referenceVersion: string | undefined
let connectionRequest = 0

async function refreshConnections() {
  const request = ++connectionRequest
  try {
    const result = await listShotImageConnections()
    if (disposed || request !== connectionRequest) return
    connections.value = result
    if (result.length && !ports.value.includes(port.value)) port.value = result[0].port
    loadConnection()
  } catch (reason) {
    if (!disposed && request === connectionRequest) error.value = (reason as Error).message
  }
}

watch(() => props.visible, visible => {
  if (visible && !checking.value && !savingVideoWorkflow.value) void refreshConnections()
})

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
  videoFile.value = undefined
  loadConnection()
})

watch([port, () => savedConnection.value?.video_output_node, () => savedConnection.value?.video_input_node,
  () => savedConnection.value?.video_positive_node, () => savedConnection.value?.video_duration_node],
() => {
  videoInputNode.value = savedConnection.value?.video_input_node || ''
  videoPromptNode.value = savedConnection.value?.video_positive_node || ''
  videoOutputNode.value = savedConnection.value?.video_output_node || ''
  videoDurationNode.value = savedConnection.value?.video_duration_node || ''
}, { immediate: true })

watch([port, videoWorkflowOpen, () => !!savedConnection.value], () => {
  if (videoWorkflowOpen.value && savedConnection.value) void refreshWorkflows()
  else resetWorkflowSelection()
})

function resetWorkflowSelection() {
  catalogRequest++
  previewRequest++
  remotePath.value = ''
  remotePreview.value = undefined
  remoteOutput.value = ''
  remoteError.value = ''
  loadingWorkflows.value = false
  loadingPreview.value = false
}

async function refreshWorkflows() {
  resetWorkflowSelection()
  remoteWorkflows.value = []
  const request = catalogRequest
  loadingWorkflows.value = true
  try {
    const paths = await listComfyWorkflows(port.value)
    if (disposed || request !== catalogRequest) return
    remoteWorkflows.value = paths
    if (paths.includes(savedVideoPath.value)) remotePath.value = savedVideoPath.value
  } catch (reason) {
    if (!disposed && request === catalogRequest) remoteError.value = (reason as Error).message
  } finally {
    if (request === catalogRequest) loadingWorkflows.value = false
  }
  if (!disposed && request === catalogRequest && remotePath.value && !remoteError.value) await previewRemoteWorkflow()
}

function selectRemoteOutput() {
  const mapping = remoteMapping.value
  const saved = savedConnection.value
  const restore = savedVideoPath.value === remotePath.value && remoteOutput.value === saved?.video_output_node
  remoteInput.value = restore
    ? mapping?.inputs.find(node => node.id === saved?.video_input_node)?.id || ''
    : mapping?.inputs.length === 1 ? mapping.inputs[0].id : ''
  remotePrompt.value = restore
    ? mapping?.prompts.find(node => node.id === saved?.video_positive_node)?.id || ''
    : mapping?.suggested_prompt || (mapping?.prompts.length === 1 ? mapping.prompts[0].id : '')
  remoteDuration.value = restore ? mapping?.durations.find(node => node.id === saved?.video_duration_node)?.id || '' : ''
}

async function previewRemoteWorkflow() {
  const request = ++previewRequest
  remotePreview.value = undefined
  remoteOutput.value = ''
  remoteError.value = ''
  loadingPreview.value = !!remotePath.value
  if (!remotePath.value) return
  try {
    const preview = await previewComfyVideoWorkflow(port.value, remotePath.value)
    if (disposed || request !== previewRequest) return
    remotePreview.value = preview
    const savedOutput = remotePath.value === savedVideoPath.value ? savedConnection.value?.video_output_node : undefined
    remoteOutput.value = savedOutput !== undefined
      ? preview.outputs.find(node => node.id === savedOutput)?.id || ''
      : preview.outputs.length === 1 ? preview.outputs[0].id : ''
    selectRemoteOutput()
  } catch (reason) {
    if (!disposed && request === previewRequest) remoteError.value = (reason as Error).message
  } finally {
    if (request === previewRequest) loadingPreview.value = false
  }
}

async function refreshJobs() {
  const current = ++refreshSequence
  try {
    const result = await listShotImageJobs(props.bookId, props.shotId, !!props.asset)
    if (disposed || current !== refreshSequence) return
    jobs.value = result
    const version = JSON.stringify(result.filter(job => job.media_kind === 'image').map(job =>
      [job.id, job.references.map(item => item.sha256),
      props.asset && job.status === 'succeeded']))
    if (version !== referenceVersion) {
      referenceVersion = version
      emit('references-changed')
    }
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
  if (!props.configurationOnly) void poll()
  if (props.asset) return
  void refreshConnections()
})

onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(timer)
})

async function check() {
  connectionRequest++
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
    const saved = connections.value.find(item => item.port === connection.port)
    connections.value = [...connections.value.filter(item => item.port !== connection.port),
      { ...saved, ...connection }]
    connectionMessage.value = devices.length
      ? `端口 ${connection.port} 已连接 · ${devices.join('、')}` : `端口 ${connection.port} 已连接`
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    checking.value = false
  }
}

async function saveVideoWorkflow(source: 'remote' | 'file') {
  const chosenPort = port.value
  const file = videoFile.value
  const preview = remotePreview.value
  if (savingVideoWorkflow.value) return
  connectionRequest++
  savingVideoWorkflow.value = true
  remoteError.value = ''
  try {
    let saved
    if (source === 'remote') {
      if (!preview || !remoteMapping.value || !remoteInput.value || !remotePrompt.value) return
      saved = await selectComfyVideoWorkflow(chosenPort, {
        path: remotePath.value, sha256: preview.sha256, input_node: remoteInput.value,
        positive_node: remotePrompt.value, output_node: remoteOutput.value,
        duration_node: remoteDuration.value,
      })
    } else {
      if (!file || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 API 工作流 JSON。')
      saved = await saveShotVideoWorkflow(chosenPort, {
        workflow: await file.text(), input_node: videoInputNode.value,
        positive_node: videoPromptNode.value, output_node: videoOutputNode.value,
        duration_node: videoDurationNode.value,
      })
    }
    const connection = connections.value.find(item => item.port === chosenPort)
    if (connection) Object.assign(connection, saved)
    if (source === 'file' && chosenPort === port.value) resetWorkflowSelection()
    if (!disposed) emit('workflow-configured', chosenPort)
  } catch (reason) {
    if (!disposed && chosenPort === port.value) remoteError.value = (reason as Error).message
  } finally {
    savingVideoWorkflow.value = false
  }
}

function onImageWorkflowSaved(chosenPort: number, saved: SavedImageWorkflow) {
  connectionRequest++
  const connection = connections.value.find(item => item.port === chosenPort)
  if (connection) Object.assign(connection, { image_dynamic_reference_capacity: undefined }, saved)
  emit('workflow-configured', chosenPort)
}

function submitImageForm(event: SubmitEvent) {
  void submit((event.submitter as HTMLButtonElement | null)?.value === 'sequence' ? 'sequence' : 'image')
}

async function submit(mode: 'sequence' | 'image' | 'video') {
  if (!canSubmit.value || (mode !== 'video' && (used.value.length > 5 || imageBlock.value)) ||
    (mode !== 'image' && !videoConfigured.value) || (mode === 'video' && !currentImage.value)) return
  busy.value = true
  error.value = ''
  try {
    const input = {
      port: port.value, request_id: requestIds[mode] ||= crypto.randomUUID(),
      skip_optional_assets: skipped.value,
      generate_video: mode === 'sequence',
    }
    if (mode === 'video') {
      await createShotVideoJob(props.bookId, props.shotId, { port: input.port, request_id: input.request_id })
    } else if (workflowSource.value === 'custom') {
      const file = workflowFile.value
      if (!file || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 API 工作流 JSON。')
      await createShotImageJob(props.bookId, props.shotId, {
        ...input, positive_node: positiveNode.value, negative_node: negativeNode.value,
        output_node: outputNode.value, workflow: await file.text(),
        expected_reference_hashes: used.value.filter(item => item.image_status !== 'missing').map(item => item.image_sha256),
        reference_nodes: used.value.map(item => referenceNodes.value[item.asset_id] || ''),
      }, !!props.asset)
    } else {
      await createShotImageJob(props.bookId, props.shotId, { ...input, use_saved_workflow: true }, !!props.asset)
    }
    delete requestIds[mode]
    ready.value = false
    await refreshJobs()
  } catch (reason) {
    error.value = (reason as Error).message
    emit('references-changed')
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
    await updateShotImageJob(props.bookId, props.shotId, job.id, action, !!props.asset)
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
  <section class="cloud" :class="{ 'cloud-standalone': asset || configurationOnly }">
    <h3 v-if="!configurationOnly"><Cloud :size="17" /> {{ asset ? '参考图生成记录' : '生成与预览' }}</h3>
    <div v-if="!asset && !configurationOnly" class="media-results">
      <div v-if="!currentImage && !currentVideo" class="media-empty">
        <ClapperboardIcon :size="29" />
        {{ !ready && !refreshError ? '正在读取生成结果…' : active ? '生成任务已排队，请查看任务记录' : '暂无归档图片或视频' }}
      </div>
      <div v-if="!asset && currentImage" class="job">
        <strong class="media-label"><Image :size="16" /> 当前图片</strong>
        <div class="previews">
          <a v-for="image in currentImage.images" :key="image.filename"
            :href="shotImageUrl(bookId, shotId, currentImage.id, image.filename, false)" target="_blank" rel="noopener">
            <img :src="shotImageUrl(bookId, shotId, currentImage.id, image.filename, false)" alt="当前镜头图片" loading="lazy">
            <small>{{ image.width }} × {{ image.height }}</small>
          </a>
        </div>
      </div>
      <div v-if="!asset && currentVideo" class="job">
        <strong class="media-label"><Video :size="16" /> 当前视频</strong>
        <p v-if="currentVideo.source_image_job_id !== currentImage?.id">此视频使用上一版图片。重新生成视频将使用当前图片。</p>
        <div v-for="video in currentVideo.videos" :key="currentVideo.id + video.filename" class="previews">
          <video :src="shotVideoUrl(bookId, shotId, currentVideo.id, video.filename)" controls playsinline preload="metadata"></video>
          <a :href="shotVideoUrl(bookId, shotId, currentVideo.id, video.filename)" download>下载 MP4 · {{ video.width }} × {{ video.height }} · {{ (video.duration_ms / 1000).toFixed(1) }} 秒</a>
        </div>
      </div>
    </div>
    <label v-if="!asset && connections.length" class="connection-select">已保存的云端连接
      <select :value="savedConnection ? port : 0" :disabled="checking || savingVideoWorkflow || busy"
        @change="port = Number(($event.target as HTMLSelectElement).value)">
        <option :value="0" disabled>选择连接</option>
        <option v-for="connection in connections" :key="connection.port" :value="connection.port">
          {{ connection.ssh_host || '本地转发' }} · {{ connection.port }}
        </option>
      </select>
    </label>
    <details v-if="!asset" class="cloud-disclosure" :open="!ports.length">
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
          <input v-model.number="port" type="number" :list="portListId" min="1024" max="65535" required :disabled="checking">
          <datalist :id="portListId"><option v-for="saved in ports" :key="saved" :value="saved" /></datalist>
        </label>
        <label>ComfyUI Bearer Token
          <input v-model="token" type="password" autocomplete="off" placeholder="留空时使用已保存的 Token" :disabled="checking">
        </label>
        <button :disabled="checking">{{ checking ? '检查中…' : '检查连接并保存凭证' }}</button>
        <p v-if="connectionMessage" role="status">{{ connectionMessage }}</p>
      </form>
    </details>

    <ShotImageWorkflowPicker v-if="!asset" :key="savedConnection?.port || 0" :connection="savedConnection"
      :disabled="disabled || busy || checking" @saved="onImageWorkflowSaved" />
    <details v-if="!asset" class="cloud-disclosure" @toggle="videoWorkflowOpen = ($event.target as HTMLDetailsElement).open">
      <summary>图生视频工作流 · {{ videoConfigured ? '已配置' : '待配置' }}</summary>
      <p v-if="savedVideoPath">当前使用 {{ savedVideoPath }}</p>
      <p>正式输出为横屏 MP4，分辨率以工作流实际输出为准。</p>
      <p v-if="savedConnection?.video_output_node && !remotePreview">
        已保存节点 · 输出 {{ savedConnection.video_output_node }} · 源图 {{ savedConnection.video_input_node }}
        · 提示词 {{ savedConnection.video_positive_node }}
      </p>
      <p v-if="savedConnection?.video_duration_node">按分镜时长生成 · 节点 {{ savedConnection.video_duration_node }}</p>
      <p v-if="!savedConnection">请先保存 SSH 隧道连接。</p>
      <template v-else>
        <form @submit.prevent="saveVideoWorkflow('remote')">
          <label>ComfyUI 工作流
            <select v-model="remotePath" :disabled="loadingWorkflows || savingVideoWorkflow" @change="previewRemoteWorkflow">
              <option value="">{{ loadingWorkflows ? '正在读取工作流…' : '请选择工作流' }}</option>
              <option v-for="path in remoteWorkflows" :key="path" :value="path">{{ path }}</option>
            </select>
          </label>
          <p v-if="!loadingWorkflows && !remoteWorkflows.length && !remoteError">ComfyUI 工作流目录中没有可选的 JSON 文件。</p>
          <p v-if="loadingPreview" role="status">正在识别工作流节点…</p>
          <label v-if="remotePreview && (remotePreview.outputs.length > 1 || !remoteOutput)">正式输出
            <select v-model="remoteOutput" required @change="selectRemoteOutput">
              <option value="">请选择输出节点</option>
              <option v-for="node in remotePreview.outputs" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
            </select>
          </label>
          <div v-if="remoteMapping" class="nodes">
            <label v-if="remoteMapping.inputs.length > 1 || !remoteInput">源图
              <select v-model="remoteInput" required>
                <option value="">请选择源图节点</option>
                <option v-for="node in remoteMapping.inputs" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
              </select>
            </label>
            <label v-if="remoteMapping.prompts.length > 1 || !remotePrompt">视频提示词
              <select v-model="remotePrompt" required>
                <option value="">请选择提示词节点</option>
                <option v-for="node in remoteMapping.prompts" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
              </select>
            </label>
            <label v-if="remoteMapping.durations?.length">时长节点（整数秒）
              <select v-model="remoteDuration">
                <option value="">使用工作流默认时长</option>
                <option v-for="node in remoteMapping.durations" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
              </select>
            </label>
          </div>
          <div class="actions">
            <button type="button" :disabled="loadingWorkflows || savingVideoWorkflow" @click="refreshWorkflows">刷新列表</button>
            <button :disabled="!remoteMapping || !remoteInput || !remotePrompt || savingVideoWorkflow">使用此工作流</button>
          </div>
        </form>
      </template>
      <p v-if="remoteError" role="alert">{{ remoteError }}</p>
      <details v-if="savedConnection" :key="savedConnection.port">
        <summary>高级配置 · 导入 API JSON</summary>
        <form @submit.prevent="saveVideoWorkflow('file')">
          <label>视频 API 工作流 JSON
            <input type="file" accept=".json,application/json" required @change="videoFile = ($event.target as HTMLInputElement).files?.[0]">
          </label>
          <div class="nodes">
            <label>源图 LoadImage 节点 ID<input v-model.trim="videoInputNode" required></label>
            <label>视频提示词节点 ID<input v-model.trim="videoPromptNode" required></label>
            <label>视频正式输出节点 ID<input v-model.trim="videoOutputNode" required></label>
            <label>时长节点 ID（可选）<input v-model.trim="videoDurationNode" maxlength="128" placeholder="PrimitiveInt 节点 ID"></label>
          </div>
          <p>指定时长节点后，每个镜头按分镜时长向上取整至整秒生成。</p>
          <button :disabled="savingVideoWorkflow">保存视频工作流</button>
        </form>
      </details>
    </details>

    <form v-if="!asset && !configurationOnly" class="generate-form" @submit.prevent="submitImageForm">
      <label>图片 API 工作流
        <select v-model="workflowSource">
          <option value="saved">{{ savedConnection?.image_workflow_path || '使用从 ComfyUI 选择的工作流' }}</option>
          <option value="custom">本次导入 API 工作流 JSON</option>
        </select>
      </label>
      <template v-if="workflowSource === 'custom'">
        <label>API 工作流 JSON
          <input type="file" accept=".json,application/json" required @change="workflowFile = ($event.target as HTMLInputElement).files?.[0]">
        </label>
        <div class="nodes">
          <label>正向文本节点 ID<input v-model.trim="positiveNode"></label>
          <label>负向文本节点 ID（可选）<input v-model.trim="negativeNode"></label>
          <label>正式输出节点 ID<input v-model.trim="outputNode"></label>
        </div>
        <p>FLUX 3 Klein 生产版自动匹配节点。其他工作流请填写正向文本和正式输出节点 ID。</p>
      </template>
      <p v-if="missing.length" role="status">先用所选图片工作流生成参考图，归档后再用同一工作流生成镜头图片：{{ missing.map(item => item.display_name + ' · ' + item.variant_key).join('、') }}</p>
      <p v-if="usesTextReferences && used.length <= 5" class="generation-status">
        未绑定图片输入节点的参考资产，将通过文字描述加入镜头提示词。
      </p>
      <template v-if="references?.length">
        <label v-for="item in references.filter(item => !item.required && item.image_status !== 'missing')" :key="item.asset_id" class="optional-ref">
          <input v-model="skipped" type="checkbox" :value="item.asset_id"> 跳过可选参考图 {{ item.display_name }} · {{ item.variant_key }}
        </label>
        <ol v-if="used.length">
          <li v-for="item in used" :key="item.asset_id">
            {{ item.display_name }} · {{ item.variant_key }}
            <label v-if="workflowSource === 'custom'">LoadImage 节点 ID（可选）<input v-model.trim="referenceNodes[item.asset_id]"></label>
          </li>
        </ol>
        <p v-if="used.length > 5" role="alert">最多使用 5 张参考图。请跳过本次不需要的可选参考图。</p>
      </template>
      <p v-if="disabled" class="generation-status">请先保存镜头修改，或等待当前操作完成。</p>
      <p v-else-if="active" class="generation-status">有任务尚未结束，请查看下方记录。</p>
      <p v-else-if="!savedConnection" class="generation-status">请先检查并保存 SSH 隧道连接。</p>
      <p v-else-if="imageBlock" class="generation-status">{{ imageBlock }}</p>
      <p v-else-if="!videoConfigured" class="generation-status">生成视频前，请先保存图生视频工作流。</p>
      <div class="actions">
        <button type="submit" value="image" class="shot-primary" :disabled="!canSubmit || !!imageBlock || used.length > 5">
          {{ currentImage ? '重新生成图片' : '生成图片' }}
        </button>
        <button type="submit" value="sequence" :disabled="!canSubmit || !!imageBlock || used.length > 5 || !videoConfigured">
          生成图片和视频
        </button>
        <button type="button" :disabled="!canSubmit || !currentImage || !videoConfigured" @click="submit('video')">
          {{ currentVideo ? '重新生成视频' : '生成视频' }}
        </button>
      </div>
    </form>

    <p v-if="error || refreshError" role="alert">{{ error || refreshError }}</p>
    <p v-if="asset && ready && !jobs.length">暂无生成记录。</p>
    <details v-if="!configurationOnly && jobs.length" class="cloud-disclosure history" :open="asset || active || jobs[0]?.status === 'failed'">
      <summary>任务记录（{{ jobs.length }}）<span v-if="!asset"> · {{ labels[jobs[0]?.status] || jobs[0]?.status }}</span></summary>
      <article v-for="job in jobs" :key="job.id" class="job">
        <strong>{{ job.media_kind === 'video' ? '视频' : '图片' }} · {{ labels[job.status] || job.status }}</strong>
        <small v-if="job.elapsed_ms != null"> · {{ (job.elapsed_ms / 1000).toFixed(1) }} 秒</small>
        <small v-if="job.prompt_id">云端 ID {{ job.prompt_id }}</small>
        <p v-if="job.error">{{ job.error }}</p>
        <details v-if="job.references.length">
          <summary>本次关联 {{ job.references.length }} 张参考图</summary>
          <ol><li v-for="item in job.references" :key="item.asset_id">
            {{ item.display_name }} · {{ item.variant_key }} ·
            <code v-if="item.sha256" :title="item.sha256">{{ item.sha256.slice(0, 12) }}</code>
            <span v-else>待归档</span>
            <span v-if="item.usage_note"> · {{ item.usage_note }}</span>
          </li></ol>
        </details>
        <button v-if="['waiting_remote', 'waiting_download'].includes(job.status)"
          :disabled="busy" @click="update(job, 'resume')">{{ job.status === 'waiting_remote' ? '恢复查询' : '恢复下载' }}</button>
        <button v-if="['submission_unknown', 'waiting_remote'].includes(job.status)"
          :disabled="busy" @click="update(job, 'resolve-unknown')">核对后结束本地任务</button>
        <div v-if="asset && job.images.length" class="previews">
          <div v-for="image in job.images" :key="image.filename">
            <a :href="shotImageUrl(bookId, shotId, job.id, image.filename, !!asset)" target="_blank" rel="noopener">
              <img :src="shotImageUrl(bookId, shotId, job.id, image.filename, !!asset)" alt="生成图片" loading="lazy">
              <small>{{ image.width }} × {{ image.height }}</small>
            </a>
          </div>
        </div>
      </article>
    </details>
  </section>
</template>

<style scoped>
.cloud { min-width: 0; padding: 13px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 10px; }
.cloud-standalone { margin-top: 14px; }
.cloud h3, .media-label { display: flex; gap: 7px; align-items: center; }
.cloud h3 { margin: 0 0 12px; font-size: 15px; }
.cloud h3 svg, .media-label svg { color: var(--primary); }
.cloud label { display: grid; gap: 5px; margin: 10px 0; font-size: 13px; font-weight: 600; }
.cloud input, .cloud select { width: 100%; min-width: 0; padding: 8px; background: var(--surface); color: var(--ink); border: 1px solid var(--line-strong); border-radius: 7px; }
.cloud p, .job small { white-space: pre-wrap; overflow-wrap: anywhere; }
.cloud [role="alert"] { color: #a12129; }
.nodes, .previews { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr)); gap: 9px; }
.previews img, .previews video { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain; background: #131b2a; border-radius: 7px; }
.previews video, .previews video + a { grid-column: 1 / -1; }
.previews small { display: block; margin-top: 4px; }
.media-label { margin: 0 0 8px; }
.media-empty { display: grid; place-content: center; justify-items: center; gap: 7px; min-height: 115px; background: var(--surface); border: 1px dashed var(--line-strong); border-radius: 8px; color: var(--ink-soft); text-align: center; padding: 10px; }
.media-results .job + .job { margin-top: 14px; }
.cloud-disclosure { margin-top: 9px; padding: 9px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
.cloud-disclosure summary { cursor: pointer; font-weight: 600; overflow-wrap: anywhere; }
.generate-form { margin-top: 14px; }
.generation-status { background: var(--primary-soft); border-radius: 7px; padding: 7px 9px; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.cloud button { cursor: pointer; padding: 7px 10px; border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); border-radius: 7px; }
.cloud button.shot-primary { color: #fff; border-color: var(--primary); background: var(--primary); }
.cloud button:disabled { opacity: .52; cursor: default; }
.history .job { border-top: 1px solid var(--line); margin-top: 10px; padding-top: 10px; }
.job > small { display: block; }
.job button { margin: 6px 8px 0 0; }
.cloud .optional-ref { display: flex; align-items: center; }
.optional-ref input { width: auto; }
</style>
