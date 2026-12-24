<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { Download, Download as EmptyIcon, FolderOpen, Plus, RefreshCw, X } from 'lucide-vue-next'
import ListEmpty from '../components/common/ListEmpty.vue'
import ListPagination from '../components/common/ListPagination.vue'
import ListSkeleton from '../components/common/ListSkeleton.vue'
import ListStatusTabs from '../components/common/ListStatusTabs.vue'
import SearchField from '../components/common/SearchField.vue'
import {
  saveFirefoxSession, changeDownload, createDownloads, getDownloadTools, listDownloads, openDownloadFolder,
  type DownloadStage, type DownloadStatus, type DownloadTask, type DownloadTools, type Quality,
} from '../api/youtubeDownloads'
import { usePagination } from '../composables/usePagination'
import { showToast } from '../services/feedback'
import { isDrawerBackdropClick } from '../utils/dialog'
import { getErrorMessage } from '../utils/errors'
import { formatDateTime, formatDuration } from '../utils/time'

const savingSession = ref(false)
async function toggleSession() {
  if (!tools.value || savingSession.value) return
  savingSession.value = true
  try {
    tools.value.firefox_session = await saveFirefoxSession(!tools.value.firefox_session)
  } catch {
    showToast({ title: '登录态设置保存失败，请重试', tone: 'danger' })
  } finally {
    savingSession.value = false
  }
}

const tasks = ref<DownloadTask[]>([])
const query = ref('')
type StatusFilter = 'all' | DownloadStatus
const statusFilter = ref<StatusFilter>('all')
const hasFilters = computed(() => !!query.value || statusFilter.value !== 'all')
const listViewport = ref<HTMLElement>()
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
const statusLabels: Record<StatusFilter, string> = { all: '全部下载', ...statuses }
const statusCounts = computed(() => {
  const counts: Record<StatusFilter, number> = {
    all: tasks.value.length, queued: 0, running: 0, cancelling: 0, cancelled: 0,
    completed: 0, failed: 0, interrupted: 0,
  }
  for (const task of tasks.value) counts[task.status]++
  return counts
})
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
    (statusFilter.value === 'all' || task.status === statusFilter.value)
    && (!term || task.title?.toLocaleLowerCase().includes(term)
      || task.video_id.toLocaleLowerCase().includes(term) || task.video_id === videoId))
})
const {
  page,
  pageSize,
  totalPages,
  pagedItems: pagedTasks,
} = usePagination(matchingTasks, { initialPageSize: 10, resetOn: [query, statusFilter] })

watch([query, statusFilter, pageSize, page], () => { listViewport.value?.scrollTo(0, 0) }, { flush: 'post' })

function openDownloadDrawer() {
  downloadDrawer.value?.showModal()
  if (!toolsReady.value && !checkingTools.value) void checkTools()
}

function closeDownloadDrawer() {
  if (!submitting.value) downloadDrawer.value?.close()
}

function clearFilters() {
  query.value = ''
  statusFilter.value = 'all'
  page.value = 1
}

function message(error: unknown) {
  return getErrorMessage(error, '操作失败，请重试')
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
    listViewport.value?.scrollTo(0, 0)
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
  <section class="download-page taf-list-view">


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

    <section class="task-list taf-list-view" aria-labelledby="downloads-title">
      <header class="taf-view-heading taf-compact-heading taf-list-heading download-list-heading">
        <h1>YouTube 下载</h1>
        <h2 id="downloads-title" ref="recordsHeading" class="taf-visually-hidden" tabindex="-1">下载记录</h2>
        <ListStatusTabs v-model="statusFilter" :labels="statusLabels" :counts="statusCounts"
          label="下载状态" panel-id="download-results" />
        <div class="taf-toolbar taf-list-toolbar">
          <SearchField v-model="query" label="搜索下载记录" placeholder="搜索视频标题、链接或 ID" />
          <button v-if="hasFilters" class="taf-list-action" type="button" aria-label="清除筛选" title="清除筛选" @click="clearFilters">
            <X :size="15" aria-hidden="true" /><span>清除筛选</span>
          </button>
          <button class="taf-list-action" type="button" :aria-label="refreshing ? '刷新中…' : '刷新'"
            title="刷新" :disabled="loading || refreshing" @click="refreshManually">
            <RefreshCw :size="15" aria-hidden="true" />
            <span>{{ refreshing ? '刷新中…' : '刷新' }}</span>
          </button>
          <button class="taf-list-action primary" type="button" aria-label="输入视频链接" title="输入视频链接"
            aria-haspopup="dialog" :disabled="submitting" @click="openDownloadDrawer">
            <Plus :size="16" aria-hidden="true" /><span>输入视频链接</span>
          </button>
        </div>
      </header>
      <div id="download-results" ref="listViewport" class="taf-list-scroll download-results" tabindex="0"
        role="tabpanel" :aria-labelledby="`download-results-status-${statusFilter}`">
        <details class="session-disclosure">
          <summary>
            <span>下载登录态</span>
            <span class="session-badge" :class="{ active: tools?.firefox_session }">
              {{ tools?.firefox_session ? '已启用' : '未启用' }}
            </span>
          </summary>
          <div class="session-disclosure-body">
            <p>请在本机 Firefox 的默认配置中打开 <a href="https://www.youtube.com/" target="_blank" rel="noopener noreferrer">YouTube</a> 并登录。启用后，下载工具会读取该浏览器的 Cookie，新开始和重试的任务将使用此账号。</p>
            <button type="button" class="download-button row-button" :disabled="!tools || savingSession" @click="toggleSession">
              {{ tools?.firefox_session ? '停用 Firefox 登录态' : '启用 Firefox 登录态' }}
            </button>
          </div>
        </details>
        <p v-if="listError" class="list-message error" role="alert">{{ listError }}</p>
        <ListSkeleton v-if="loading && !tasks.length" label="正在读取下载记录…" />
        <ListEmpty v-else-if="!tasks.length && !listError" :icon="EmptyIcon" title="还没有下载记录"
          action="添加视频链接" @action="openDownloadDrawer">
          每行粘贴一个 YouTube 视频链接，一次最多添加 100 条，按顺序下载。
        </ListEmpty>
        <div v-else-if="tasks.length && !matchingTasks.length" class="list-message-card" role="status">
          <span>没有匹配的下载记录。</span>
          <button type="button" class="download-button row-button" @click="clearFilters">清除全部筛选</button>
        </div>
        <div v-if="matchingTasks.length" class="taf-card download-table">
          <table aria-labelledby="downloads-title" :aria-busy="loading || refreshing">
            <thead>
              <tr>
                <th scope="col">视频</th>
                <th scope="col">状态</th>
                <th scope="col">时间</th>
                <th scope="col">用时</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="task in pagedTasks" :key="task.id" :class="{ 'active-download': task.status === 'running' }">
                <th scope="row" class="video">
                  <strong class="video-title" :title="task.title || task.video_id">{{ task.title || task.video_id }}</strong>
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
                <td class="timestamp" :title="`创建：${formatDateTime(task.created_at)}\n开始：${formatDateTime(task.started_at)}\n完成：${formatDateTime(task.completed_at)}`">
                  <span>{{ formatDateTime(task.completed_at || task.started_at || task.created_at) }}</span>
                  <small v-if="task.completed_at || task.started_at" class="sub-time">建于 {{ formatDateTime(task.created_at) }}</small>
                </td>
                <td class="timestamp">{{ formatDuration(task.elapsed_seconds) }}</td>
                <td class="download-actions">
                  <div class="download-action-group">
                    <button v-if="task.status === 'queued' || task.status === 'running'" class="download-button row-button" type="button"
                      :disabled="!!busyTask" @click="operate(task, 'cancel')">取消</button>
                    <button v-if="['failed', 'cancelled', 'interrupted'].includes(task.status)" class="download-button row-button" type="button"
                      :disabled="!!busyTask || !toolsReady" @click="operate(task, 'retry')">重试</button>
                    <button v-if="task.status === 'completed'" class="download-button row-button" type="button"
                      :disabled="!!busyTask" @click="operate(task, 'open-folder')">
                      <FolderOpen :size="14" aria-hidden="true" />
                      打开文件夹
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <ListPagination v-if="matchingTasks.length" v-model:page="page" v-model:page-size="pageSize" :pages="totalPages" :total="matchingTasks.length" />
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
.download-page .download-button.primary { min-width: 118px; background: var(--primary); border-color: var(--primary); color: white; }
.download-page .download-button.primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); }
.download-page :is(.download-button, .taf-list-action):disabled { opacity: .55; cursor: not-allowed; }
.download-page .icon-button { width: 38px; padding: 0; }
.download-page .row-button { min-height: 26px; padding: 2px 8px; font-size: 12px; }
.tool-notice, .form-message { padding: 8px 11px; border-radius: 8px; background: var(--surface-soft); }
.session-disclosure {
  margin-bottom: 8px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 12.5px;
  overflow: hidden;
}
.session-disclosure summary {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  cursor: pointer;
  color: var(--ink);
  font-weight: 600;
  user-select: none;
  transition: background-color .14s ease;
}
.session-disclosure summary:hover { background: var(--surface-soft); }
.session-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--surface-soft);
  color: var(--ink-soft);
  font-size: 11.5px;
  font-weight: 600;
}
.session-badge.active { background: var(--success-soft); color: #146344; }
.session-disclosure-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
  padding: 10px 14px 12px;
  border-top: 1px solid var(--line);
  background: #fafcff;
}
.session-disclosure-body p {
  flex: 1 1 320px;
  margin: 0;
  color: var(--ink-soft);
  line-height: 1.6;
}
.session-disclosure-body a { color: var(--primary); font-weight: 600; text-decoration: underline; }
.tool-notice { background: var(--warning-soft); }
.tool-notice a { margin-inline-start: 8px; text-decoration: underline; }
.form-message.error { background: #fff3f3; }
.task-list { min-width: 0; }
.download-form p, .list-message { margin: 0; }
.list-message { color: var(--muted); }
.list-message-card {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 24px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
  box-shadow: var(--shadow-card);
  color: var(--ink-soft);
  font-size: 14px;
}
.download-table { min-width: 640px; overflow: hidden; }
table { width: 100%; border-spacing: 0; font-size: 12.5px; }
th, td { text-align: start; padding: 7px 10px; vertical-align: middle; }
thead th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--surface-soft);
  color: var(--muted);
  font-size: 12px;
  font-weight: 650;
  user-select: none;
}
thead th:first-child { border-start-start-radius: 10px; }
thead th:last-child { border-start-end-radius: 10px; }
thead th, .download-actions, .timestamp { white-space: nowrap; }
.sub-time { display: block; margin-top: 2px; font-size: 11px; }
tbody tr { transition: background-color .12s ease; }
tbody tr:hover { background: #f6f9ff; }
tbody tr > * { border-top: 1px solid var(--line); }
.download-action-group { display: inline-flex; align-items: center; gap: 6px; }
.active-download { background: #f7faff; }
.video { width: 30%; min-width: 175px; max-width: 320px; overflow-wrap: anywhere; }
.video-title { display: block; font-weight: 650; }
.status { width: 17%; min-width: 125px; overflow-wrap: anywhere; }
small { color: var(--muted); font-weight: 400; }
.video small, .status > small { display: block; margin-top: 4px; }
.video-title, .output-path { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.timestamp { font-variant-numeric: tabular-nums; }
.download-progress { display: flex; align-items: center; gap: 6px; margin-top: 4px; }
.download-progress progress { flex: 1; width: 0; min-width: 40px; height: 8px; accent-color: var(--primary); }
.error { color: #a32424; }
</style>
