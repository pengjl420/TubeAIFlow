<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { Download, FolderOpen, RefreshCw } from 'lucide-vue-next'
import {
  changeDownload, createDownloads, getDownloadTools, listDownloads, openDownloadFolder,
  type DownloadStage, type DownloadStatus, type DownloadTask, type DownloadTools, type Quality,
} from '../api/youtubeDownloads'
import { formatDateTime, formatDuration } from '../utils/time'

const tasks = ref<DownloadTask[]>([])
const urlText = ref('')
const urls = computed(() => urlText.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean))
const maxBatchSize = 100
const quality = ref<Quality>(1080)
const submitting = ref(false)
const busyTask = ref('')
const submitError = ref('')
const submitNotice = ref('')
const taskError = ref<{ id: string; message: string }>()
const listError = ref('')
const loading = ref(true)
const refreshing = ref(false)
const tools = ref<DownloadTools>()
const toolError = ref('')
const checkingTools = ref(false)
const toolsReady = computed(() => !!tools.value && !tools.value.error && !toolError.value)
const canSubmit = computed(() => toolsReady.value && !checkingTools.value && !submitting.value
  && urls.value.length > 0 && urls.value.length <= maxBatchSize)
let timer: ReturnType<typeof setTimeout> | undefined
let active = false
let listRequest = 0

const statuses: Record<DownloadStatus, string> = {
  queued: '排队中', running: '下载中', cancelling: '正在取消', cancelled: '已取消',
  completed: '已完成', failed: '失败', interrupted: '已中断',
}
const stages: Record<DownloadStage, string> = {
  preparing: '正在读取视频信息', downloading: '正在下载音视频轨道',
  merging: '正在合并音视频', verifying: '正在验证视频文件',
}

function message(error: unknown) {
  return error instanceof Error ? error.message : '操作失败，请重试'
}

async function refreshTasks() {
  clearTimeout(timer)
  const request = ++listRequest
  try {
    const result = await listDownloads()
    if (active && request === listRequest) {
      tasks.value = result
      listError.value = ''
    }
  } catch (error) {
    if (active && request === listRequest) listError.value = message(error)
  } finally {
    if (active && request === listRequest) {
      loading.value = false
      const pending = tasks.value.some(task => ['queued', 'running', 'cancelling'].includes(task.status))
      if (pending) timer = setTimeout(refreshTasks, 1500)
    }
  }
}

async function checkTools() {
  checkingTools.value = true
  toolError.value = ''
  try {
    tools.value = await getDownloadTools()
  } catch (error) {
    toolError.value = message(error)
  } finally {
    checkingTools.value = false
  }
}

async function refreshManually() {
  refreshing.value = true
  try {
    await refreshTasks()
  } finally {
    refreshing.value = false
  }
}

async function submit() {
  if (!canSubmit.value) return
  submitting.value = true
  submitError.value = ''
  submitNotice.value = ''
  try {
    const created = await createDownloads(urls.value, quality.value)
    tasks.value = [...created, ...tasks.value]
    urlText.value = ''
    submitNotice.value = `已添加 ${created.length} 条下载任务`
    await refreshTasks()
  } catch (error) {
    submitError.value = message(error)
  } finally {
    submitting.value = false
  }
}

async function operate(task: DownloadTask, action: 'cancel' | 'retry' | 'open-folder') {
  busyTask.value = task.id
  taskError.value = undefined
  try {
    if (action === 'open-folder') await openDownloadFolder(task.id)
    else await changeDownload(task.id, action)
    await refreshTasks()
  } catch (error) {
    taskError.value = { id: task.id, message: message(error) }
  } finally {
    busyTask.value = ''
  }
}

onMounted(() => {
  active = true
  void refreshTasks()
  void checkTools()
})
onUnmounted(() => {
  active = false
  clearTimeout(timer)
})
</script>

<template>
  <section class="download-page">
    <header class="taf-page-heading taf-view-heading">
      <h1>YouTube 下载</h1>
    </header>

    <form class="taf-card download-form" @submit.prevent="submit">
      <div class="input-heading">
        <label for="download-links">视频链接</label>
        <span class="link-count" :class="{ error: urls.length > maxBatchSize }">{{ urls.length }} / {{ maxBatchSize }} 条</span>
      </div>
      <textarea id="download-links" v-model="urlText" rows="3" :disabled="submitting"
        :aria-invalid="!!submitError || urls.length > maxBatchSize"
        :aria-describedby="submitError ? 'download-link-help submit-error' : 'download-link-help'"
        placeholder="https://www.youtube.com/watch?v=…" required @input="submitError = ''; submitNotice = ''" />
      <div class="download-form-footer">
        <p id="download-link-help" class="field-help" :class="{ error: urls.length > maxBatchSize }">
          {{ urls.length > maxBatchSize ? `单次最多提交 ${maxBatchSize} 条链接` : '每行粘贴一个视频链接，多条链接将依次下载。' }}
        </p>
        <div class="form-actions">
          <label class="quality-field" for="download-quality">画质上限
            <select id="download-quality" v-model.number="quality" :disabled="submitting">
              <option :value="1080">1080p</option>
              <option :value="720">720p</option>
              <option :value="480">480p</option>
            </select>
          </label>
          <button class="download-button primary" type="submit" :disabled="!canSubmit">
            <Download :size="16" aria-hidden="true" />
            {{ submitting ? '正在添加…' : urls.length > 1 ? '批量下载' : '开始下载' }}
          </button>
        </div>
      </div>
      <p v-if="checkingTools || !toolsReady" class="tool-notice" role="status">
        {{ checkingTools ? '正在检查下载工具…' : toolError || tools?.error || '下载工具尚未就绪' }}
        <RouterLink v-if="!checkingTools" to="/settings/download-tools">前往下载工具设置</RouterLink>
      </p>
      <p v-if="submitError" id="submit-error" class="form-message error" role="alert">{{ submitError }}</p>
      <p v-if="submitNotice" class="form-message success" role="status">{{ submitNotice }}</p>
    </form>

    <section class="task-list" aria-labelledby="downloads-title">
      <header class="task-heading">
        <h2 id="downloads-title">下载记录</h2>
        <button class="download-button" type="button" :disabled="loading || refreshing" @click="refreshManually">
          <RefreshCw :size="15" aria-hidden="true" />
          {{ refreshing ? '刷新中…' : '刷新' }}
        </button>
      </header>
      <p v-if="listError" class="taf-card list-message error" role="alert">{{ listError }}</p>
      <p v-else-if="loading" class="taf-card list-message" role="status">正在读取下载记录…</p>
      <p v-else-if="!tasks.length" class="taf-card list-message">暂无下载记录。</p>

      <div v-if="tasks.length" class="taf-card table-scroll" tabindex="0" role="region" aria-labelledby="downloads-title">
        <table aria-labelledby="downloads-title">
          <thead>
            <tr>
              <th scope="col">视频</th>
              <th scope="col">状态</th>
              <th scope="col">创建时间</th>
              <th scope="col">开始下载时间</th>
              <th scope="col">下载完成时间</th>
              <th scope="col">下载用时</th>
              <th scope="col">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in tasks" :key="task.id" :class="{ 'active-download': task.status === 'running' }">
              <th scope="row" class="video">
                <strong>{{ task.title || task.video_id }}</strong>
                <small>最高 {{ task.quality }}p<span v-if="task.width && task.height"> · {{ task.width }} × {{ task.height }} · MP4</span></small>
                <small v-if="task.output_path" class="output-path" :title="task.output_path">{{ task.output_path }}</small>
              </th>
              <td class="status">
                <span class="status-label" :data-status="task.status">{{ statuses[task.status] }}</span>
                <small v-if="task.status === 'running' && task.stage">{{ stages[task.stage] }}</small>
                <div v-if="task.status === 'running'" class="download-progress">
                  <progress :value="task.progress ?? undefined" max="100" aria-label="当前下载阶段进度" />
                  <small v-if="task.progress !== null">{{ task.progress }}%</small>
                </div>
                <small v-if="task.error" class="error">{{ task.error }}</small>
                <small v-else-if="task.status === 'interrupted'">应用关闭时下载未完成，可以重试。</small>
                <small v-if="taskError?.id === task.id" class="error" role="alert">{{ taskError.message }}</small>
              </td>
              <td class="timestamp">{{ formatDateTime(task.created_at) }}</td>
              <td class="timestamp">{{ formatDateTime(task.started_at) }}</td>
              <td class="timestamp">{{ formatDateTime(task.completed_at) }}</td>
              <td class="timestamp">{{ formatDuration(task.elapsed_seconds) }}</td>
              <td class="actions">
                <button v-if="task.status === 'queued' || task.status === 'running'" class="download-button row-button" type="button"
                  :disabled="!!busyTask" @click="operate(task, 'cancel')">取消</button>
                <button v-if="['failed', 'cancelled', 'interrupted'].includes(task.status)" class="download-button row-button" type="button"
                  :disabled="!!busyTask || !toolsReady" @click="operate(task, 'retry')">重试</button>
                <button v-if="task.status === 'completed'" class="download-button row-button" type="button"
                  :disabled="!!busyTask" @click="operate(task, 'open-folder')">
                  <FolderOpen :size="14" aria-hidden="true" />
                  打开文件夹
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </section>
</template>

<style scoped>
.download-page { display: grid; gap: 24px; min-width: 0; }
.download-form { display: grid; min-width: 0; gap: 10px; padding: clamp(14px, 2vw, 22px); }
.input-heading, .download-form-footer, .form-actions, .task-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.input-heading label { font-size: 15px; font-weight: 700; }
.link-count, .field-help, .tool-notice, .form-message { font-size: 13px; }
.link-count, .field-help { color: var(--muted); }
.link-count { white-space: nowrap; font-variant-numeric: tabular-nums; }
.download-form textarea {
  width: 100%;
  min-height: 96px;
  padding: 12px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 10px;
  background: var(--surface-soft);
  line-height: 1.6;
  resize: vertical;
}
.download-form textarea:focus { border-color: var(--primary); background: var(--surface); }
.download-form textarea[aria-invalid="true"] { border-color: #b4232c; }
.download-form-footer { flex-wrap: wrap; row-gap: 10px; padding-top: 4px; }
.form-actions { margin-inline-start: auto; }
.quality-field { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.quality-field select { width: 106px; min-height: 38px; }
.download-page .download-button {
  display: inline-flex;
  min-height: 38px;
  padding: 6px 12px;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
}
.download-page .download-button:hover:not(:disabled) { background: var(--surface-soft); border-color: var(--primary); }
.download-page .primary { min-width: 118px; background: var(--primary); border-color: var(--primary); color: white; }
.download-page .primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); }
.download-page .download-button:disabled { opacity: .55; cursor: not-allowed; }
.download-page .row-button { min-height: 32px; padding: 4px 9px; }
.tool-notice, .form-message { padding: 8px 12px; border-radius: 8px; background: var(--surface-soft); }
.tool-notice { background: var(--warning-soft); }
.tool-notice a { margin-inline-start: 8px; text-decoration: underline; }
.success { color: #176646; background: #edf8f2; }
.form-message.error { background: #fff3f3; }
.task-list { display: grid; gap: 12px; min-width: 0; }
.task-heading h2, p { margin: 0; }
.task-heading h2 { font-size: 19px; }
.list-message { padding: 20px; color: var(--muted); }
.table-scroll { overflow-x: auto; }
table { width: 100%; min-width: 900px; border-collapse: collapse; font-size: 13px; }
th, td { text-align: start; padding: 12px; vertical-align: top; }
thead { background: var(--surface-soft); color: var(--muted); }
thead th, .actions, .timestamp { white-space: nowrap; }
tbody tr { border-top: 1px solid var(--line); }
.active-download { background: #f7faff; }
.video { width: 30%; min-width: 175px; max-width: 320px; overflow-wrap: anywhere; }
.video strong { font-weight: 650; }
.status { width: 17%; min-width: 125px; overflow-wrap: anywhere; }
.status-label {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 12px;
  background: #edf1f5;
  color: #445366;
  font-size: 12px;
  font-weight: 650;
  white-space: nowrap;
}
.status-label[data-status="running"] { background: #e5eeff; color: #184caa; }
.status-label[data-status="completed"] { background: #e6f5ed; color: #176646; }
.status-label[data-status="failed"] { background: #fdeaea; color: #a32424; }
.status-label[data-status="cancelling"], .status-label[data-status="interrupted"] {
  background: #fff1d9;
  color: #79540b;
}
small { color: var(--muted); font-weight: 400; }
.video small, .status > small { display: block; margin-top: 4px; }
.output-path { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.timestamp { font-variant-numeric: tabular-nums; }
.download-progress { display: flex; align-items: center; gap: 6px; margin-top: 4px; }
.download-progress progress { flex: 1; width: 0; min-width: 40px; height: 8px; accent-color: var(--primary); }
.error { color: #a32424; }
@media (max-width: 560px) {
  .download-form-footer { display: grid; grid-template-columns: minmax(0, 1fr); }
  .form-actions { display: grid; grid-template-columns: 1fr 1fr; align-items: end; margin: 0; }
  .quality-field { display: grid; gap: 4px; }
  .quality-field select { width: 100%; }
}
</style>
