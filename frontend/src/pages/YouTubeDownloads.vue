<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { Download, FolderOpen, Plus, RefreshCw, X } from 'lucide-vue-next'
import SearchField from '../components/common/SearchField.vue'
import {
  changeDownload, createDownloads, getDownloadTools, listDownloads, openDownloadFolder,
  type DownloadStage, type DownloadStatus, type DownloadTask, type DownloadTools, type Quality,
} from '../api/youtubeDownloads'
import { showToast } from '../services/feedback'
import { isDrawerBackdropClick } from '../utils/dialog'
import { formatDateTime, formatDuration } from '../utils/time'

const tasks = ref<DownloadTask[]>([])
const query = ref('')
const statusFilter = ref<DownloadStatus | ''>('')
const page = ref(1)
const pageSize = 10
const downloadDrawer = ref<HTMLDialogElement>()
const recordsHeading = ref<HTMLHeadingElement>()
const urlText = ref('')
const urls = computed(() => urlText.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean))
const maxBatchSize = 100
const quality = ref<Quality>(1080)
const submitting = ref(false)
const busyTask = ref('')
const submitError = ref('')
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
const matchingTasks = computed(() => {
  const search = query.value.trim()
  const term = search.toLocaleLowerCase()
  const link = URL.canParse(search) ? new URL(search) : null
  const videoId = link && /(^|\.)(youtube\.com|youtu\.be)$/.test(link.hostname)
    ? link.searchParams.get('v') || link.pathname.split('/').filter(Boolean).pop()
    : null
  return tasks.value.filter(task =>
    (!statusFilter.value || task.status === statusFilter.value)
    && (!term || task.title?.toLocaleLowerCase().includes(term)
      || task.video_id.toLocaleLowerCase().includes(term) || task.video_id === videoId))
})
const totalPages = computed(() => Math.max(1, Math.ceil(matchingTasks.value.length / pageSize)))
const pagedTasks = computed(() => {
  const start = (page.value - 1) * pageSize
  return matchingTasks.value.slice(start, start + pageSize)
})

watch([query, statusFilter], () => { page.value = 1 })
watch(totalPages, count => { page.value = Math.min(page.value, count) })

function openDownloadDrawer() {
  downloadDrawer.value?.showModal()
  if (!toolsReady.value && !checkingTools.value) void checkTools()
}

function closeDownloadDrawer() {
  if (!submitting.value) downloadDrawer.value?.close()
}

function clearFilters() {
  query.value = ''
  statusFilter.value = ''
  page.value = 1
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
  try {
    const created = await createDownloads(urls.value, quality.value)
    if (!active) return
    tasks.value = [...created, ...tasks.value]
    urlText.value = ''
    downloadDrawer.value?.close()
    clearFilters()
    void refreshTasks()
    showToast({ title: `已添加 ${created.length} 条下载任务`, tone: 'success' })
    await nextTick()
    recordsHeading.value?.focus({ preventScroll: true })
    window.scrollTo({ top: 0 })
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
    <h1 class="taf-visually-hidden">YouTube 下载</h1>

    <dialog ref="downloadDrawer" class="taf-drawer download-drawer" aria-labelledby="download-drawer-title"
      @cancel.prevent="closeDownloadDrawer" @click.self="isDrawerBackdropClick($event) && closeDownloadDrawer()">
      <header class="taf-drawer-header">
        <h2 id="download-drawer-title">输入视频链接</h2>
        <button class="download-button icon-button" type="button" aria-label="关闭下载抽屉" :disabled="submitting" @click="closeDownloadDrawer">
          <X :size="18" aria-hidden="true" />
        </button>
      </header>
      <form class="download-form" @submit.prevent="submit">
        <div class="taf-drawer-body download-form-body">
          <div class="input-heading">
            <label for="download-links">视频链接</label>
            <span class="link-count" :class="{ error: urls.length > maxBatchSize }">{{ urls.length }} / {{ maxBatchSize }} 条</span>
          </div>
          <textarea id="download-links" v-model="urlText" rows="7" :disabled="submitting"
            :aria-invalid="!!submitError || urls.length > maxBatchSize"
            :aria-describedby="submitError ? 'download-link-help submit-error' : 'download-link-help'"
            placeholder="https://www.youtube.com/watch?v=…" autofocus required @input="submitError = ''" />
          <p id="download-link-help" class="field-help" :class="{ error: urls.length > maxBatchSize }">
            {{ urls.length > maxBatchSize ? `单次最多提交 ${maxBatchSize} 条链接` : '每行粘贴一个视频链接，多条链接将依次下载。' }}
          </p>
          <label class="quality-field">画质上限
            <select id="download-quality" v-model.number="quality" :disabled="submitting">
              <option :value="1080">1080p</option>
              <option :value="720">720p</option>
              <option :value="480">480p</option>
            </select>
          </label>
          <p v-if="checkingTools" class="field-help" role="status">正在检测下载工具…</p>
          <p v-else-if="!toolsReady" class="tool-notice" role="status">
            {{ toolError || tools?.error || '下载工具尚未就绪' }}
            <RouterLink to="/settings/download-tools">前往下载工具设置</RouterLink>
          </p>
          <p v-if="submitError" id="submit-error" class="form-message error" role="alert">{{ submitError }}</p>
        </div>
        <footer class="download-form-footer">
          <button class="download-button" type="button" :disabled="submitting" @click="closeDownloadDrawer">取消</button>
          <button class="download-button primary" type="submit" :disabled="!canSubmit">
            <Download :size="16" aria-hidden="true" />
            {{ submitting ? '正在添加…' : urls.length > 1 ? '批量下载' : '开始下载' }}
          </button>
        </footer>
      </form>
    </dialog>

    <section class="task-list" aria-labelledby="downloads-title">
      <header class="taf-view-heading taf-compact-heading">
        <h2 id="downloads-title" ref="recordsHeading" class="taf-record-heading" tabindex="-1">下载记录</h2>
        <div class="taf-toolbar taf-header-toolbar">
          <template v-if="tasks.length">
            <SearchField v-model="query" label="搜索下载记录" placeholder="搜索视频标题、链接或 ID" />
            <select v-model="statusFilter" aria-label="下载状态筛选">
              <option value="">全部状态</option>
              <option v-for="(label, status) in statuses" :key="status" :value="status">{{ label }}</option>
            </select>
          </template>
          <button class="download-button" type="button" :disabled="loading || refreshing" @click="refreshManually">
            <RefreshCw :size="15" aria-hidden="true" />
            {{ refreshing ? '刷新中…' : '刷新' }}
          </button>
          <button class="download-button primary" type="button" aria-haspopup="dialog" :disabled="submitting" @click="openDownloadDrawer">
            <Plus :size="16" aria-hidden="true" /> 输入视频链接
          </button>
        </div>
      </header>
      <p v-if="listError" class="taf-card list-message error" role="alert">{{ listError }}</p>
      <p v-else-if="loading" class="taf-card list-message" role="status">正在读取下载记录…</p>
      <p v-else-if="!tasks.length" class="taf-card list-message">暂无下载记录。</p>

      <div v-if="tasks.length && !matchingTasks.length" class="taf-state">
        <p role="status">没有匹配的下载记录。</p>
        <button type="button" class="download-button" @click="clearFilters">清除筛选</button>
      </div>
      <div v-if="matchingTasks.length" class="taf-card table-scroll" tabindex="0" role="region" aria-labelledby="downloads-title">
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
            <tr v-for="task in pagedTasks" :key="task.id" :class="{ 'active-download': task.status === 'running' }">
              <th scope="row" class="video">
                <strong>{{ task.title || task.video_id }}</strong>
                <small>最高 {{ task.quality }}p<span v-if="task.width && task.height"> · {{ task.width }} × {{ task.height }} · MP4</span></small>
                <small v-if="task.output_path" class="output-path" :title="task.output_path">{{ task.output_path }}</small>
              </th>
              <td class="status">
                <span class="taf-status" :data-status="task.status">{{ statuses[task.status] }}</span>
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
      <nav v-if="totalPages > 1" class="download-pagination" aria-label="下载记录分页">
        <button class="download-button" type="button" :disabled="page <= 1" @click="page--">上一页</button>
        <span role="status">第 {{ page }} / {{ totalPages }} 页</span>
        <button class="download-button" type="button" :disabled="page >= totalPages" @click="page++">下一页</button>
      </nav>
    </section>
  </section>
</template>

<style scoped>
.download-page { min-width: 0; }
.download-drawer { --drawer-padding: clamp(14px, 3vw, 22px); }
.download-drawer[open] { display: flex; flex-direction: column; animation: download-drawer-slide .18s ease-out; }
@keyframes download-drawer-slide { from { transform: translateX(100%); } }
@media (prefers-reduced-motion: reduce) { .download-drawer[open] { animation: none; } }
.download-form { display: flex; flex: 1; flex-direction: column; min-height: 0; }
.download-form-body { display: grid; align-content: start; gap: 10px; padding: 16px var(--drawer-padding); }
.input-heading, .download-form-footer {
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
.download-form-footer {
  flex-wrap: wrap;
  justify-content: flex-end;
  padding: 14px var(--drawer-padding) max(14px, env(safe-area-inset-bottom));
  border-top: 1px solid var(--line);
}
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
.download-page .icon-button { width: 38px; padding: 0; }
.download-page .row-button { min-height: 32px; padding: 4px 9px; }
.tool-notice, .form-message { padding: 8px 12px; border-radius: 8px; background: var(--surface-soft); }
.tool-notice { background: var(--warning-soft); }
.tool-notice a { margin-inline-start: 8px; text-decoration: underline; }
.form-message.error { background: #fff3f3; }
.task-list { min-width: 0; }
.task-list > :not(header) + :not(header) { margin-top: 12px; }
.download-form p, .list-message { margin: 0; }
.taf-header-toolbar select { width: auto; }
.list-message { padding: 20px; color: var(--muted); }
.table-scroll { overflow-x: auto; }
.download-pagination {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  color: var(--muted);
  font-size: 13px;
}
table { width: 100%; min-width: 900px; border-collapse: collapse; font-size: 13px; }
th, td { text-align: start; padding: 12px; vertical-align: top; }
thead { background: var(--surface-soft); color: var(--muted); }
thead th, .actions, .timestamp { white-space: nowrap; }
tbody tr { border-top: 1px solid var(--line); }
.active-download { background: #f7faff; }
.video { width: 30%; min-width: 175px; max-width: 320px; overflow-wrap: anywhere; }
.video strong { font-weight: 650; }
.status { width: 17%; min-width: 125px; overflow-wrap: anywhere; }
small { color: var(--muted); font-weight: 400; }
.video small, .status > small { display: block; margin-top: 4px; }
.output-path { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.timestamp { font-variant-numeric: tabular-nums; }
.download-progress { display: flex; align-items: center; gap: 6px; margin-top: 4px; }
.download-progress progress { flex: 1; width: 0; min-width: 40px; height: 8px; accent-color: var(--primary); }
.error { color: #a32424; }
</style>
