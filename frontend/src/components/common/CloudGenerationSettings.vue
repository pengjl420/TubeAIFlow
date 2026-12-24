<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ComfyResources from './ComfyResources.vue'
import ShotImageWorkflowPicker from './ShotImageWorkflowPicker.vue'
import {
  checkHostKey, checkShotImageConnection, getDefaultShotConnection, listShotImageConnections, saveDefaultShotConnection,
  listComfyWorkflows, previewComfyVideoWorkflow, saveShotVideoWorkflow, selectComfyVideoWorkflow,
  type ShotImageConnection, type SavedImageWorkflow, type VideoWorkflowPreview,
} from '../../api/shotBooks'
import { confirmAction } from '../../services/feedback'

const port = ref(8189)
const defaultPort = ref<number>()
const loading = ref(true)
const loadFailed = ref(false)
const savingDefault = ref(false)
const error = ref('')
let disposed = false
let connectionRequest = 0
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
const videoFile = ref<File>()
const videoInputNode = ref('')
const videoPromptNode = ref('')
const videoOutputNode = ref('')
const videoWidthNode = ref('')
const remoteWidth = ref('')
const videoHeightNode = ref('')
const remoteHeight = ref('')
const videoDurationNode = ref('')
const savingVideoWorkflow = ref(false)
const savedConnection = computed(() => connections.value.find(connection => connection.port === port.value))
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
const checking = ref(false)

async function refreshConnections(preferredPort?: number) {
  const request = ++connectionRequest
  loading.value = true
  loadFailed.value = false
  error.value = ''
  try {
    const [rows, defaults] = await Promise.all([listShotImageConnections(), getDefaultShotConnection()])
    if (disposed || request !== connectionRequest) return
    connections.value = rows
    defaultPort.value = defaults?.port
    port.value = preferredPort ?? defaultPort.value ?? rows[0]?.port ?? 8189
    loadConnection()
  } catch (reason) {
    if (!disposed && request === connectionRequest) {
      error.value = (reason as Error).message
      loadFailed.value = true
    }
  } finally {
    if (request === connectionRequest) loading.value = false
  }
}

async function saveDefault() {
  if (!savedConnection.value || savingDefault.value) return
  savingDefault.value = true
  error.value = ''
  try {
    const saved = await saveDefaultShotConnection(port.value)
    defaultPort.value = saved.port
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    savingDefault.value = false
  }
}

onMounted(() => void refreshConnections())
onBeforeUnmount(() => { disposed = true })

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
  token.value = ''
  connectionMessage.value = ''
  videoFile.value = undefined
  loadConnection()
})

watch([port, () => savedConnection.value?.video_output_node, () => savedConnection.value?.video_input_node,
  () => savedConnection.value?.video_positive_node, () => savedConnection.value?.video_width_node, () => savedConnection.value?.video_height_node, () => savedConnection.value?.video_duration_node],
() => {
  videoInputNode.value = savedConnection.value?.video_input_node || ''
  videoPromptNode.value = savedConnection.value?.video_positive_node || ''
  videoOutputNode.value = savedConnection.value?.video_output_node || ''
  videoWidthNode.value = savedConnection.value?.video_width_node || ''
  videoHeightNode.value = savedConnection.value?.video_height_node || ''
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
  remoteWidth.value = restore ? saved?.video_width_node || '' : ''
  remoteHeight.value = restore ? saved?.video_height_node || '' : ''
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
    if (connection.ssh_host) {
      const { ssh_host, ssh_port } = connection
      const result = await checkHostKey(ssh_host, ssh_port)
      if (!result.trusted) {
        const changed = result.previous.length > 0
        const title = changed ? '警告：SSH 主机指纹已变化' : '首次连接 SSH 主机'
        const previous = changed ? '\n原指纹：\n' + result.previous.join('\n') : ''
        const message = title + '\n' + ssh_host + ':' + ssh_port + previous
          + '\n当前指纹（' + result.algorithm + '）\n' + result.fingerprint
          + '\n\n请通过云平台控制台独立核对。无法确认时请取消。'
        if (changed) {
          if (window.prompt(message + '\n确认实例变更后，输入当前指纹最后 8 位以替换应用记录。')
              !== result.fingerprint.slice(-8)) throw new Error('未替换 SSH 指纹，连接已取消。')
        } else if (!(await confirmAction({
          title,
          description: message + '\n确认信任并继续连接？',
          confirmText: '信任并继续',
          tone: 'warning',
        }))) {
          throw new Error('未信任 SSH 主机，连接已取消。')
        }
        if (!(await checkHostKey(ssh_host, ssh_port, result.approval)).trusted) {
          throw new Error('核对期间 SSH 指纹发生变化，已停止连接。请重新核对。')
        }
      }
    }
    const { devices } = await checkShotImageConnection(connection, value, password)
    await refreshConnections(connection.port)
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
        ...(remoteHeight.value && { height_node: remoteHeight.value }),
        ...(remoteWidth.value && { width_node: remoteWidth.value }),
      })
    } else {
      if (!file || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 API 工作流 JSON。')
      saved = await saveShotVideoWorkflow(chosenPort, {
        workflow: await file.text(), input_node: videoInputNode.value,
        positive_node: videoPromptNode.value, output_node: videoOutputNode.value,
        duration_node: videoDurationNode.value,
        ...(videoHeightNode.value && { height_node: videoHeightNode.value }),
        ...(videoWidthNode.value && { width_node: videoWidthNode.value }),
      })
    }
    const connection = connections.value.find(item => item.port === chosenPort)
    if (connection) Object.assign(connection, { video_width_node: '', video_height_node: '' }, saved)
    if (source === 'file' && chosenPort === port.value) resetWorkflowSelection()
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
}

</script>

<template>
  <section id="comfyui" class="cloud-generation-settings">
    <h2>ComfyUI 生成配置</h2>
    <p class="intro">单镜、参考图和批量生成均使用默认连接及其工作流。</p>
    <p v-if="loading" role="status">正在读取生成配置…</p>
    <button v-if="loadFailed" type="button" class="secondary-button" @click="refreshConnections()">重试</button>
    <div v-show="!loading && !loadFailed">
      <div v-if="connections.length" class="connection-row">
        <label class="connection-select">云端连接
          <select :value="savedConnection ? port : 0" :disabled="checking || savingVideoWorkflow || savingDefault"
            @change="port = Number(($event.target as HTMLSelectElement).value)">
            <option :value="0" disabled>选择连接</option>
            <option v-for="connection in connections" :key="connection.port" :value="connection.port">
              {{ connection.ssh_host || '本地转发' }} · {{ connection.port }}{{ connection.port === defaultPort ? '（默认）' : '' }}
            </option>
          </select>
        </label>
        <div class="actions">
          <button v-if="defaultPort !== port" type="button" class="secondary-button"
            :disabled="!savedConnection || checking || savingDefault || savingVideoWorkflow" @click="saveDefault">
            {{ savingDefault ? '保存中…' : '设为默认' }}
          </button>
          <span class="config-state" role="status" :class="{ configured: defaultPort === port }">
            {{ defaultPort === port ? '默认连接' : defaultPort === undefined ? '尚未设置默认连接' : '' }}
          </span>
        </div>
      </div>
      <ComfyResources v-if="savedConnection" :key="port" :port="port" />
      <details class="cloud-disclosure" :open="!ports.length">
        <summary>SSH 隧道</summary>
        <form @submit.prevent="check">
          <label class="compact-field">隧道模式
            <select v-model="managed" :disabled="checking || savingDefault || savingVideoWorkflow">
              <option :value="true">应用内 SSH</option>
              <option :value="false">已有本地 SSH 隧道</option>
            </select>
          </label>
          <template v-if="managed">
            <p>首次连接或主机指纹变化时，请对照云平台控制台核对指纹。确认后仅在本应用中信任。</p>
            <div class="field-row">
              <label>SSH 主机<input v-model.trim="host" required :disabled="checking || savingDefault || savingVideoWorkflow"></label>
              <label class="short-field">SSH 用户<input v-model.trim="user" required :disabled="checking || savingDefault || savingVideoWorkflow"></label>
              <label class="port-field">SSH 端口<input v-model.number="sshPort" type="number" min="1" max="65535" required :disabled="checking || savingDefault || savingVideoWorkflow"></label>
              <label class="port-field">远端 ComfyUI 端口<input v-model.number="remotePort" type="number" min="1" max="65535" required :disabled="checking || savingDefault || savingVideoWorkflow"></label>
            </div>
            <div class="field-row">
              <label class="compact-field">SSH 认证
                <select v-model="sshAuth" :disabled="checking || savingDefault || savingVideoWorkflow">
                  <option value="key">密钥或 ssh-agent</option>
                  <option value="password">SSH 登录密码</option>
                </select>
              </label>
              <label v-if="sshAuth === 'password'">SSH 登录密码
                <input v-model="sshPassword" type="password" autocomplete="new-password" maxlength="4096"
                  :placeholder="hasSavedPassword ? '留空沿用已保存的密码' : '输入实例的 SSH 密码'"
                  :required="!hasSavedPassword" :disabled="checking || savingDefault || savingVideoWorkflow">
              </label>
            </div>
          </template>
          <p v-else>填写绑定在 127.0.0.1 的转发端口。恢复任务时，该端口需指向同一实例。</p>
          <div class="field-row">
            <label class="port-field">本地转发端口
              <input v-model.number="port" type="number" list="cloud-comfy-ports" min="1024" max="65535" required :disabled="checking || savingDefault || savingVideoWorkflow">
              <datalist id="cloud-comfy-ports"><option v-for="saved in ports" :key="saved" :value="saved" /></datalist>
            </label>
            <label>ComfyUI Bearer Token
              <input v-model="token" type="password" autocomplete="off" :required="!savedConnection"
                :placeholder="savedConnection ? '留空沿用已保存的 Token' : '输入 ComfyUI Token'" :disabled="checking || savingDefault || savingVideoWorkflow">
            </label>
          </div>
          <div class="actions">
            <button class="primary-button" :disabled="checking || savingDefault || savingVideoWorkflow">{{ checking ? '正在验证…' : '验证并保存' }}</button>
          </div>
          <p v-if="connectionMessage" role="status">{{ connectionMessage }}</p>
        </form>
      </details>

      <ShotImageWorkflowPicker :key="savedConnection?.port || 0" :connection="savedConnection"
        :disabled="checking || savingDefault" @saved="onImageWorkflowSaved" />
      <details class="cloud-disclosure" @toggle="videoWorkflowOpen = ($event.target as HTMLDetailsElement).open">
        <summary>图生视频工作流 <span class="config-state" :class="{ configured: videoConfigured }">{{ videoConfigured ? '已配置' : '待配置' }}</span></summary>
        <p v-if="savedVideoPath">已保存 <strong>{{ savedVideoPath }}</strong></p>
        <p v-else>输出横屏 MP4，项目可指定分辨率。自定义工作流请同时绑定宽高整数节点。</p>
        <p v-if="savedConnection?.video_output_node && !remotePreview">
          已保存节点 · 输出 {{ savedConnection.video_output_node }} · 源图 {{ savedConnection.video_input_node }}
          · 提示词 {{ savedConnection.video_positive_node }}
        </p>
        <p v-if="savedConnection?.video_duration_node">时长跟随分镜 · 节点 {{ savedConnection.video_duration_node }}</p>
        <p v-if="savedConnection?.video_ltx23_compatibility && !remoteMapping?.ltx23_compatibility">
          LTX 2.3 · 时长跟随分镜 · 使用镜头首图及最多四张参考图
        </p>
        <p v-if="!savedConnection">请先验证并保存 SSH 隧道。</p>
        <template v-else>
          <form @submit.prevent="saveVideoWorkflow('remote')">
            <label class="workflow-field">云端 API 工作流
              <select v-model="remotePath" :disabled="loadingWorkflows || savingVideoWorkflow" @change="previewRemoteWorkflow">
                <option value="">{{ loadingWorkflows ? '正在读取工作流…' : '请选择工作流' }}</option>
                <option v-for="path in remoteWorkflows" :key="path" :value="path">{{ path }}</option>
              </select>
            </label>
            <p v-if="!loadingWorkflows && !remoteWorkflows.length && !remoteError">云端工作流目录中没有 JSON 文件。</p>
            <p v-if="loadingPreview" role="status">正在识别工作流节点…</p>
            <label v-if="remotePreview && (remotePreview.outputs.length > 1 || !remoteOutput)">正式输出
              <select v-model="remoteOutput" required @change="selectRemoteOutput">
                <option value="">请选择输出节点</option>
                <option v-for="node in remotePreview.outputs" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
              </select>
            </label>
            <div v-if="remoteMapping" class="field-row">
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
              <label v-if="!remoteMapping.ltx23_compatibility">宽度节点（可选）
                <select v-model="remoteWidth">
                  <option value="">自动识别或跟随工作流</option>
                  <option v-for="node in remoteMapping.durations" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
                </select>
              </label>
              <label v-if="!remoteMapping.ltx23_compatibility">高度节点（可选）
                <select v-model="remoteHeight">
                  <option value="">自动识别或跟随工作流</option>
                  <option v-for="node in remoteMapping.durations" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
                </select>
              </label>
              <label v-if="remoteMapping.durations?.length">时长节点（整数秒）
                <select v-model="remoteDuration">
                  <option value="">使用工作流默认时长</option>
                  <option v-for="node in remoteMapping.durations" :key="node.id" :value="node.id">{{ node.label }} · {{ node.id }}</option>
                </select>
              </label>
            </div>
            <p v-if="remoteMapping?.ltx23_compatibility">LTX 2.3 · 时长跟随分镜 · 使用镜头首图及最多四张参考图</p>
            <div class="actions">
              <button :disabled="!remoteMapping || !remoteInput || !remotePrompt || savingVideoWorkflow" class="primary-button">{{ savingVideoWorkflow ? '保存中…' : '保存工作流' }}</button>
              <button type="button" class="secondary-button" :disabled="loadingWorkflows || savingVideoWorkflow" @click="refreshWorkflows">刷新列表</button>
            </div>
          </form>
        </template>
        <p v-if="remoteError" role="alert">{{ remoteError }}</p>
        <details v-if="savedConnection" :key="savedConnection.port" class="advanced-config">
          <summary>导入本地 API JSON</summary>
          <form @submit.prevent="saveVideoWorkflow('file')">
            <label class="workflow-field">视频工作流文件
              <input type="file" accept=".json,application/json" required @change="videoFile = ($event.target as HTMLInputElement).files?.[0]">
            </label>
            <div class="field-row">
              <label class="compact-field">源图节点 ID<input v-model.trim="videoInputNode" required placeholder="LoadImage"></label>
              <label class="compact-field">提示词节点 ID<input v-model.trim="videoPromptNode" required></label>
              <label class="compact-field">输出节点 ID<input v-model.trim="videoOutputNode" required></label>
              <label class="compact-field">宽度节点 ID（可选）<input v-model.trim="videoWidthNode" maxlength="128" placeholder="PrimitiveInt"></label>
              <label class="compact-field">高度节点 ID（可选）<input v-model.trim="videoHeightNode" maxlength="128" placeholder="PrimitiveInt"></label>
              <label class="compact-field">时长节点 ID（可选）<input v-model.trim="videoDurationNode" maxlength="128" placeholder="PrimitiveInt"></label>
            </div>
            <p>绑定时长节点后，镜头时长向上取整至整秒。</p>
            <div class="actions"><button class="primary-button" :disabled="savingVideoWorkflow">保存视频工作流</button></div>
          </form>
        </details>
      </details>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style>
/* Shared by the SSH, image and video forms in this panel. */
.cloud-generation-settings {
  scroll-margin-top: 8px;
  min-width: 0;
  padding: clamp(16px, 2vw, 22px);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
}
.cloud-generation-settings h2 { margin: 0; font-size: 18px; line-height: 1.4; }
.cloud-generation-settings p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.cloud-generation-settings .intro { margin: 4px 0 16px; }
.cloud-generation-settings strong { color: var(--ink); font-weight: 600; }
.cloud-generation-settings [role="alert"] { color: var(--danger); }
.cloud-generation-settings > [role="alert"] { margin-top: 12px; }
.cloud-generation-settings .connection-row,
.cloud-generation-settings .field-row {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: 10px 12px;
  min-width: 0;
}
.cloud-generation-settings label {
  display: grid;
  gap: 4px;
  width: min(100%, 254px);
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  line-height: 1.5;
}
.cloud-generation-settings .connection-select { width: min(100%, 340px); }
.cloud-generation-settings .workflow-field { width: min(100%, 440px); }
.cloud-generation-settings .compact-field { width: min(100%, 176px); }
.cloud-generation-settings .short-field { width: min(100%, 128px); }
.cloud-generation-settings .port-field { width: min(100%, 124px); }
.cloud-generation-settings .port-field input { width: min(100%, 96px); }
.cloud-generation-settings input,
.cloud-generation-settings select {
  width: 100%;
  min-width: 0;
  min-height: 36px;
  padding: 6px 10px;
  border-radius: 7px;
  font-size: 13px;
  font-weight: 400;
}
.cloud-generation-settings select {
  padding-right: 34px;
  text-overflow: ellipsis;
}
.cloud-generation-settings :is(button, input, select, summary):focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.cloud-generation-settings .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.cloud-generation-settings .actions button,
.cloud-generation-settings > button { min-height: 36px; padding: 6px 12px; font-size: 13px; }
.cloud-generation-settings .config-state {
  padding: 3px 7px;
  border-radius: 6px;
  color: var(--muted);
  background: var(--surface-soft);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}
.cloud-generation-settings .config-state:empty { display: none; }
.cloud-generation-settings .config-state.configured { color: var(--success); background: var(--success-soft); }
.cloud-generation-settings .connection-row .config-state { align-content: center; min-height: 36px; }
.cloud-generation-settings .cloud-disclosure {
  max-width: 820px;
  margin-top: 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface-soft);
}
.cloud-generation-settings .cloud-disclosure > summary {
  padding: 10px 12px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 14px;
  font-weight: 600;
}
.cloud-generation-settings .cloud-disclosure > summary .config-state { margin-left: 4px; }
.cloud-generation-settings .cloud-disclosure[open] { padding-bottom: 12px; }
.cloud-generation-settings .cloud-disclosure[open] > summary { border-bottom: 1px solid var(--line); border-radius: 8px 8px 0 0; }
.cloud-generation-settings .cloud-disclosure > :not(summary) { margin: 10px 12px 0; }
.cloud-generation-settings form,
.cloud-generation-settings fieldset {
  display: grid;
  gap: 10px;
  min-width: 0;
}
.cloud-generation-settings fieldset { margin: 0; padding: 0; border: 0; }
.cloud-generation-settings .advanced-config { border-top: 1px solid var(--line); padding-top: 10px; }
.cloud-generation-settings .advanced-config > summary { color: var(--primary); cursor: pointer; font-size: 13px; }
.cloud-generation-settings .advanced-config form { margin-top: 10px; }
.cloud-generation-settings .reference-nodes { margin: 0; padding-left: 22px; font-size: 13px; overflow-wrap: anywhere; }
.cloud-generation-settings .reference-nodes li + li { margin-top: 4px; }
.cloud-generation-settings .reference-nodes button { margin-left: 6px; min-height: 30px; padding: 3px 8px; font-size: 12px; }
</style>
