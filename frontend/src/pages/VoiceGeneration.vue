<script setup lang="ts">
import { generationTime } from '../utils/voiceTime'
import { loadEnglishSegmentMode, saveEnglishSegmentMode, type EnglishSegmentMode } from '../utils/voicePreferences'
import { AudioLines as EmptyIcon } from 'lucide-vue-next'
import ListEmpty from '../components/common/ListEmpty.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { AlertTriangle, AudioLines, CheckCircle2, ChevronLeft, ChevronRight, Clock3, Cloud, Copy, Cpu, Download, FileText, Loader2, MoreVertical, Pause, Pencil, Play, Plus, RefreshCw, RotateCcw, Trash2, X, XCircle } from 'lucide-vue-next'
import { listReader } from '../api/listCache'
import BatchActionBar from '../components/common/BatchActionBar.vue'
import ListSkeleton from '../components/common/ListSkeleton.vue'
import ListPagination from '../components/common/ListPagination.vue'
import ListStatusTabs from '../components/common/ListStatusTabs.vue'
import ReleaseDateDialog from '../components/common/ReleaseDateDialog.vue'
import ReleaseDateFilter from '../components/common/ReleaseDateFilter.vue'
import ReleaseDateInput from '../components/common/ReleaseDateInput.vue'
import SearchField from '../components/common/SearchField.vue'
import { useBatchSelection } from '../composables/useBatchSelection'
import { isDrawerBackdropClick } from '../utils/dialog'
import { compareByReleaseDate, matchesReleaseDate, productionReleaseTone, releaseDateFromToday, shiftReleaseDate } from '../utils/releaseDate'
import { listVoices, type VoiceProfile } from '../api/voices'
import { voiceTagText } from '../utils/tts'
import {
  batchDeleteVoiceGenerationTasks,
  deleteVoiceGenerationTask,
  listVoiceGenerationTasks,
  getVoiceGenerationTask,
  pauseVoiceGenerationTask,
  reconcileVoiceCloudBatch,
  renameVoiceGenerationTask,
  resumeVoiceGenerationTask,
  retryVoiceGenerationSubtitles,
  saveVoiceReleaseDate,
  voiceGenerationAudioUrl,
  voiceGenerationSegmentAudioUrl,
  voiceGenerationSubtitleUrl,
  type VoiceGenerationTask,
} from '../api/voiceGeneration'
import { getDefaultShotConnection } from '../api/shotBooks'
import { listChannels, type ChannelItem } from '../api/channels'
import { createPlanAndGenerateAudio, previewTranscript, type TranscriptPreview } from '../api/videoPlans'
import { activeProgress, cloudProgress, searchTranscripts } from '../api/voiceGeneration'
import { ApiError } from '../api/client'
import { confirmAction, dismissToast, showToast, type ToastOptions } from '../services/feedback'


const route = useRoute()
const releaseDateDialog = ref<InstanceType<typeof ReleaseDateDialog>>()
const trackProduction = ref(true)
const newReleaseDateDefault = ref(releaseDateFromToday(2))
const newReleaseDateSelection = ref<string | null>()
const newReleaseDate = computed({
  get: () => newReleaseDateSelection.value === undefined ? newReleaseDateDefault.value : newReleaseDateSelection.value,
  set: value => { newReleaseDateSelection.value = value === newReleaseDateDefault.value ? undefined : value },
})
const newReleaseDateBase = computed(() => newReleaseDate.value || releaseDateFromToday(0))
const previousReleaseDate = computed(() => shiftReleaseDate(newReleaseDateBase.value, -1))
const nextReleaseDate = computed(() => shiftReleaseDate(newReleaseDateBase.value, 1))
const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
const newReleaseDateLabel = computed(() => {
  const tag = newReleaseDate.value
  if (!tag || !/^[0-9]{8}$/.test(tag)) return '未设置'
  const target = new Date(Number(tag.slice(0, 4)), Number(tag.slice(4, 6)) - 1, Number(tag.slice(6, 8)))
  if (Number.isNaN(target.getTime())) return ''
  const now = releaseCalendar.value
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const diffDays = Math.round((target.getTime() - today.getTime()) / 86_400_000)
  const weekday = weekdays[target.getDay()]
  if (diffDays === 0) return `今天 · ${weekday}`
  if (diffDays === 1) return `明天 · ${weekday}`
  if (diffDays === 2) return `后天 · ${weekday}`
  if (diffDays === -1) return `昨天 · ${weekday}`
  return weekday
})
const releaseDateFilter = ref('')
const releaseCalendar = ref(new Date())
const voices = ref<VoiceProfile[]>([])
const tasks = ref<VoiceGenerationTask[]>([])
const voiceProfileId = ref('')
const channels = ref<ChannelItem[]>([])
const channelId = ref('')
const matchingChannelsForVoice = computed(() =>
  channels.value.filter(ch => ch.voice_profile_id && ch.voice_profile_id === voiceProfileId.value),
)
const selectedVoice = computed(() => voices.value.find(voice => voice.id === voiceProfileId.value))
const cloudCompatibleVoices = computed(() => voices.value.filter(voice => voice.tts_engine === 'qwen3_tts' && voice.language === 'en-US'))
const executionKey = 'tube.voice.execution'
const execution = ref<'local' | 'cloud'>('local')
try {
  if (localStorage.getItem(executionKey) === 'cloud') execution.value = 'cloud'
} catch {
  // Storage may be blocked. Keep the selection in memory for this page.
}
watch(execution, value => {
  try {
    localStorage.setItem(executionKey, value)
  } catch {
    // The current selection still applies for this session.
  }
})
const cloudVoiceIncompatible = computed(() => execution.value === 'cloud'
  && !!selectedVoice.value
  && (selectedVoice.value.tts_engine !== 'qwen3_tts' || selectedVoice.value.language !== 'en-US'))
const text = ref('')
const planDrawer = ref<HTMLDialogElement | null>(null)
const planDrawerHeading = ref<HTMLElement | null>(null)
const drawerError = ref('')
const historyPanel = ref<HTMLElement | null>(null)
const title = ref('')
const outputFilename = ref('')
const customFilenameOpen = ref(false)
const filenameInput = ref<HTMLInputElement | null>(null)
const submitting = ref(false)
const loading = ref(false)
const voiceLoading = ref(false)
const taskError = ref('')
const voiceError = ref('')
const taskConfirming = ref(false)
type TaskPanel = 'segments' | 'details'
const taskDrawer = ref<HTMLDialogElement | null>(null)
const taskDrawerHeading = ref<HTMLElement | null>(null)
const taskDrawerId = ref('')
const taskPanel = ref<TaskPanel>('details')
const drawerCopyFeedback = ref('')
const taskMenuId = ref('')
let taskMenuTrigger: HTMLButtonElement | null = null
const renameDialog = ref<HTMLDialogElement | null>(null)
const renameInput = ref<HTMLInputElement | null>(null)
const renameTaskId = ref('')
const originalTaskName = ref('')
const taskName = ref('')
const renameError = ref('')
const renaming = ref(false)
const canRename = computed(() => !!taskName.value.trim() && taskName.value.trim() !== originalTaskName.value)
const audioErrors = ref<Record<string, boolean>>({})
let playingAudio: HTMLAudioElement | null = null
const operatingTaskId = ref('')
const batchDeleting = ref(false)
const taskSearch = ref('')
const statusLabels = {
  all: '全部配音', running: '生成中', queued: '排队中', paused: '已暂停', failed: '失败', completed: '已完成',
}
const statusFilter = ref<keyof typeof statusLabels>('all')
const taskPage = ref(1)
const pageSize = ref(10)
const segmentPages = ref<Record<string, number>>({})
const segmentPageSize = 10
const lastUpdatedAt = ref<Date | null>(null)
let pollTimer: number | undefined
let pageRevision = 0
let mounted = false
let taskRequest: Promise<void> | null = null
let lastToastId: number | undefined

function notify(options: ToastOptions) {
  if (lastToastId !== undefined) dismissToast(lastToastId)
  lastToastId = showToast(options)
}

function notifyError(cause: unknown, title: string) {
  notify({ title, description: message(cause, '请稍后重试。'), tone: 'danger' })
}

const splitLines = (value: string) => value.split(/\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]/).map(line => line.trim()).filter(Boolean)
const transcriptLines = computed(() => splitLines(text.value))
const transcriptLength = computed(() => Array.from(text.value).length)
const isChineseTranscript = computed(() => /[\p{Script=Han}]/u.test(text.value))
const isEnglishTranscript = computed(() => !isChineseTranscript.value && /[A-Za-z]/.test(text.value))
const transcriptWordCount = computed(() => text.value.trim() ? text.value.trim().split(/\s+/).length : 0)
const preview = ref<TranscriptPreview | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewCanRetry = ref(false)
const previewSource = ref('')
const englishMode = ref<EnglishSegmentMode>(loadEnglishSegmentMode())
watch(englishMode, value => {
  saveEnglishSegmentMode(value)
})
const previewRevision = ref(0)
const currentPreview = computed(() => previewSource.value === text.value ? preview.value : null)
const shortSegmentCount = computed(() => currentPreview.value?.segments.filter(segment => segment.word_count != null && segment.word_count < 250).length ?? 0)

watch([text, englishMode, previewRevision], ([transcript, mode], _, onCleanup) => {
  preview.value = null
  previewError.value = ''
  previewCanRetry.value = false
  previewSource.value = ''
  if (!transcriptLines.value.length) {
    previewLoading.value = false
    return
  }
  previewLoading.value = true
  const controller = new AbortController()
  const timer = window.setTimeout(async () => {
    try {
      const result = await previewTranscript(transcript, controller.signal, mode)
      if (!controller.signal.aborted) {
        preview.value = result
        previewSource.value = transcript
        previewLoading.value = false
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        previewError.value = message(error, '分段预览失败，请重试。')
        previewCanRetry.value = !(error instanceof ApiError && error.status === 400)
        previewSource.value = transcript
        previewLoading.value = false
      }
    }
  }, 250)
  onCleanup(() => {
    window.clearTimeout(timer)
    controller.abort()
    previewLoading.value = false
  })
})
const videoExtension = /\.(mp4|mov|mkv|webm|avi|m4v)$/i
const invalidFilename = /[<>:"/\\|?*\x00-\x1f]/
const reservedFilename = /^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])\s*(?:\.|$)/i
const defaultFilename = computed(() => {
  const stem = Array.from(title.value.trim().replace(videoExtension, '')
    .replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/^[ .]+|[ .]+$/g, '')).slice(0, 64).join('').replace(/[ .]+$/g, '')
  return !stem || reservedFilename.test(stem) ? '配音.wav' : stem.replace(/\.wav$/i, '') + '.wav'
})
const normalizedFilename = computed(() => {
  const name = outputFilename.value.trim().replace(videoExtension, '')
  return name ? (/\.wav$/i.test(name) ? name : name + '.wav') : defaultFilename.value
})
const filenameError = computed(() => {
  if (invalidFilename.test(outputFilename.value)) return '文件名中不能使用路径或跨平台不支持的字符。'
  const stem = normalizedFilename.value.slice(0, -4)
  if (!stem.trim() || /[ .]$/.test(stem)) return '文件名不能为空或以空格、句点结尾。'
  if (reservedFilename.test(stem)) return '此文件名为系统保留名称，请更换。'
  if (normalizedFilename.value.length > 200) return '加上 .wav 后，文件名不能超过 200 个字符。'
  return ''
})
const showFilenameInput = computed(() => customFilenameOpen.value || !!outputFilename.value.trim() || !!filenameError.value)
function openCustomFilename() {
  customFilenameOpen.value = true
  void nextTick(() => filenameInput.value?.focus())
}
function resetCustomFilename() {
  outputFilename.value = ''
  customFilenameOpen.value = false
}
const validation = computed(() => {
  if (!title.value.trim()) return '请填写视频标题。'
  if (!selectedVoice.value) return '请选择参考音色。'
  if (cloudVoiceIncompatible.value) return '云 GPU 配音需要英文 Qwen3-TTS 音色。'
  if (filenameError.value) return filenameError.value
  if (!transcriptLines.value.length) return '请粘贴或输入已分段的逐字稿。'

  if (previewSource.value === text.value && previewError.value) return previewError.value
  if (!currentPreview.value) return '正在计算配音分段。'
  return ''
})
const planFooterStatus = computed<{ tone: 'muted' | 'warning' | 'error' | 'ready'; text: string }>(() => {
  if (filenameError.value) return { tone: 'error', text: '请先修正输出文件名' }
  if (cloudVoiceIncompatible.value) return { tone: 'warning', text: '所选音色不支持云 GPU 配音' }
  const missing: string[] = []
  if (!title.value.trim()) missing.push('视频标题')
  if (!selectedVoice.value) missing.push('参考音色')
  if (!transcriptLines.value.length) missing.push('逐字稿')
  if (missing.length) return { tone: 'muted', text: `待填写：${missing.join('、')}` }
  if (previewSource.value === text.value && previewError.value) return { tone: 'error', text: '逐字稿分段校验未通过' }
  if (previewLoading.value || !currentPreview.value) return { tone: 'muted', text: '正在计算配音分段…' }
  return { tone: 'ready', text: `已就绪 · 共 ${currentPreview.value.segments.length} 段` }
})
const readTasks = listReader('voice', listVoiceGenerationTasks)
const detailTask = ref<VoiceGenerationTask>()
const detailError = ref('')
const drawerTask = computed(() => {
  const row = tasks.value.find(task => task.id === taskDrawerId.value)
  return row && detailTask.value?.id === row.id
    ? { ...row, segments: detailTask.value.segments, text: detailTask.value.text } : row
})
let detailRevision = 0
async function loadTaskDetail() {
  const id = taskDrawerId.value
  const revision = ++detailRevision
  detailError.value = ''
  try {
    const item = await getVoiceGenerationTask(id)
    if (revision === detailRevision && id === taskDrawerId.value) detailTask.value = item
  } catch (cause) {
    if (revision === detailRevision) detailError.value = message(cause, '无法获取任务详情')
  }
}
async function copyTranscript(task: VoiceGenerationTask) {
  closeTaskMenu(true)
  try { await copyText(task.text || (await getVoiceGenerationTask(task.id)).text, '逐字稿已复制') }
  catch (cause) { taskError.value = message(cause, '无法获取逐字稿') }
}
const transcriptMatches = ref(new Set<string>())
const searchError = ref('')
watch(taskSearch, (value, _, cleanup) => {
  transcriptMatches.value = new Set()
  searchError.value = ''
  if (!value.trim()) return
  let valid = true
  const timer = window.setTimeout(async () => {
    try {
      const ids = await searchTranscripts(value.trim())
      if (valid) transcriptMatches.value = new Set(ids)
    } catch { if (valid) searchError.value = '逐字稿搜索失败，当前仅显示基本信息匹配结果。' }
  }, 220)
  cleanup(() => { valid = false; window.clearTimeout(timer) })
})
const statusCounts = computed(() => {
  const counts = { all: tasks.value.length, running: 0, queued: 0, paused: 0, failed: 0, completed: 0 }
  for (const task of tasks.value) counts[task.status]++
  return counts
})
const activeCount = computed(() => statusCounts.value.running + statusCounts.value.queued)
const subtitlesPending = computed(() => tasks.value.some(task => task.subtitle_status === 'pending' || task.subtitle_status === 'cloud_queued'))
const operationBusy = computed(() => !!operatingTaskId.value || taskConfirming.value || batchDeleting.value)
const compareVoiceTasks = compareByReleaseDate<VoiceGenerationTask>(task => task.status === 'completed')
const filteredTasks = computed(() => {
  const query = taskSearch.value.trim().toLocaleLowerCase()
  const priority: Record<string, number> = { running: 0, queued: 1, paused: 2, failed: 3, completed: 4 }
  return tasks.value.filter(task => statusFilter.value === 'all' || task.status === statusFilter.value)
    .filter(task => matchesReleaseDate(releaseDateFilter.value, task.release_date))
    .filter(task => !query || transcriptMatches.value.has(task.id) || [task.id, task.display_name, task.video_title || '', task.output_filename, task.voice_profile_name, task.text || '']
      .some(value => value.toLocaleLowerCase().includes(query)))
    .sort((a, b) => compareVoiceTasks(a, b)
      || (priority[a.status] ?? 9) - (priority[b.status] ?? 9)
      || (a.status === 'queued' && b.status === 'queued'
        ? a.queue_sequence - b.queue_sequence
        : new Date(b.created_at).getTime() - new Date(a.created_at).getTime()))
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredTasks.value.length / pageSize.value)))
const pagedTasks = computed(() => filteredTasks.value.slice((taskPage.value - 1) * pageSize.value, taskPage.value * pageSize.value))
const {
  selectedIds: selectedTaskIds,
  selectedCount: selectedTaskCount,
  selectableAllCount: selectableTaskAllCount,
  selectablePageCount: selectableTaskPageCount,
  allPageSelected: allTaskPageSelected,
  somePageSelected: someTaskPageSelected,
  isSelected: isTaskSelected,
  toggleItem: toggleTaskSelection,
  togglePage: toggleTaskPage,
  selectAll: selectAllTasks,
  clearSelection: clearTaskSelection,
  removeIds: removeSelectedTaskIds,
} = useBatchSelection(filteredTasks, pagedTasks, {
  getId: task => task.id,
  canSelect: task => task.status !== 'running',
})

function taskSegments(task: VoiceGenerationTask) {
  return task.segments || []
}

function segmentTotalPages(task: VoiceGenerationTask) {
  return Math.max(1, Math.ceil(taskSegments(task).length / segmentPageSize))
}

function segmentPage(task: VoiceGenerationTask) {
  return Math.min(segmentPages.value[task.id] || 1, segmentTotalPages(task))
}

function pagedTaskSegments(task: VoiceGenerationTask) {
  const start = (segmentPage(task) - 1) * segmentPageSize
  return taskSegments(task).slice(start, start + segmentPageSize)
}

function setSegmentPage(task: VoiceGenerationTask, page: number) {
  pauseSegmentAudio(task.id)
  segmentPages.value[task.id] = Math.min(Math.max(1, page), segmentTotalPages(task))
}

async function copyText(message: string, successTitle: string) {
  const sourceTask = taskDrawerId.value
  let copied = false
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(message)
      copied = true
    }
  } catch {
    // Fall back to the local selection API when clipboard permission is unavailable.
  }
  if (!copied) {
    const focused = document.activeElement
    const textarea = document.createElement('textarea')
    try {
      textarea.value = message
      textarea.setAttribute('readonly', '')
      textarea.style.position = 'fixed'
      textarea.style.opacity = '0'
      const dialog = focused instanceof HTMLElement ? focused.closest('dialog[open]') : null
      const container = dialog || document.body
      container.appendChild(textarea)
      textarea.select()
      copied = document.execCommand('copy')
    } catch {
      copied = false
    } finally {
      textarea.remove()
      if (focused instanceof HTMLElement) focused.focus()
    }
  }
  if (sourceTask && sourceTask === taskDrawerId.value) {
    drawerCopyFeedback.value = copied ? successTitle : '复制失败，请检查浏览器的剪贴板权限。'
    return
  }
  notify(copied
    ? { title: successTitle, tone: 'success' }
    : { title: '复制失败', description: '浏览器未允许访问剪贴板，请重试。', tone: 'danger', duration: 4000 })
}

function taskSegmentCount(task: VoiceGenerationTask) {
  return task.segment_count || splitLines(task.text || '').length
}

function message(cause: unknown, fallback: string) {
  if (!(cause instanceof Error)) return fallback
  const detail = (cause as { details?: { detail?: unknown } }).details?.detail
  return typeof detail === 'string' ? detail : cause.message
}

async function loadVoices() {
  if (voiceLoading.value) return
  voiceLoading.value = true
  try {
    const [voiceRows, channelRows] = await Promise.all([
      listVoices(),
      listChannels().catch(() => [] as ChannelItem[]),
    ])
    voices.value = voiceRows
    channels.value = channelRows
    if (!voices.value.some(voice => voice.id === voiceProfileId.value)) {
      voiceProfileId.value = voices.value[0]?.id ?? ''
    }
    voiceError.value = ''
  } catch (cause) {
    voiceError.value = message(cause, '音色加载失败')
  } finally {
    voiceLoading.value = false
  }
}

watch(voiceProfileId, (vpId) => {
  if (!vpId) return
  const bound = channels.value.filter(ch => ch.voice_profile_id === vpId)
  if (bound.length === 1) {
    channelId.value = bound[0].id
  } else if (channelId.value && !bound.some(ch => ch.id === channelId.value)) {
    channelId.value = ''
  }
})

async function refreshTasks(manual = false, poll = false) {
  if (manual) loading.value = true
  if (!taskRequest) {
    const revision = pageRevision
    taskRequest = (async () => {
      try {
        const items = await readTasks(poll, rows => {
          if (mounted && revision === pageRevision && !lastUpdatedAt.value) tasks.value = rows
        })
        if (!mounted || revision !== pageRevision) return
        if (items && taskDrawerId.value) void loadTaskDetail()
        if (!items && activeCount.value) void updateProgress(tasks.value, false)
        if (!items) return
        const target = route.query.task
        if (typeof target === 'string' && target && !items.some(item => item.id === target)) {
          try { items.unshift(await getVoiceGenerationTask(target)) }
          catch (cause) { if (!(cause instanceof ApiError) || cause.status !== 404) throw cause }
        }
        if (!mounted || revision !== pageRevision) return
        tasks.value = items
        void updateProgress(tasks.value, true)
        lastUpdatedAt.value = new Date()
        taskError.value = ''
      } catch (cause) {
        if (mounted && revision === pageRevision) taskError.value = message(cause, '任务加载失败')
      } finally {
        taskRequest = null
        loading.value = false
      }
    })()
  }
  await taskRequest
}

const samples = ref<Awaited<ReturnType<typeof cloudProgress>>>({})
let progressRevision = 0
async function updateProgress(rows: VoiceGenerationTask[], includeWaiting: boolean) {
  const revision = ++progressRevision
  if (rows.some(row => row.execution === 'cloud' && row.status === 'running')) {
    void cloudProgress().catch(() => ({})).then(data => {
      if (mounted && revision === progressRevision) samples.value = data
    })
  } else samples.value = {}
  const active = rows.filter(row => row.execution !== 'cloud' && (row.status === 'running'
    || (includeWaiting && row.attempt_count && ['paused', 'queued'].includes(row.status))))
  if (!active.length) return
  try {
    const progress = await activeProgress(includeWaiting)
    if (revision !== progressRevision || !mounted) return
    for (const row of tasks.value) {
      if (active.some(item => item.id === row.id && item.status === row.status && item.started_at === row.started_at)
        && row.id in progress) {
        if (row.id === taskDrawerId.value && row.completed_segments !== progress[row.id]) void loadTaskDetail()
        row.completed_segments = progress[row.id]
      }
    }
  } catch { /* A progress sample can be retried on the next tick. */ }
}

async function refreshAfterMutation() {
  await taskRequest
  if (mounted) await refreshTasks()
}

function revealTask(id: string) {
  taskSearch.value = id
  statusFilter.value = 'all'
  releaseDateFilter.value = ''
  taskPage.value = 1
  focusHistory()
}

function focusHistory() {
  void nextTick(() => {
    historyPanel.value?.focus({ preventScroll: true })
    historyPanel.value?.scrollTo(0, 0)
  })
}

function clearFilters() {
  taskSearch.value = ''
  statusFilter.value = 'all'
  releaseDateFilter.value = ''
  taskPage.value = 1
}

function audioStarted(event: Event) {
  const audio = event.currentTarget as HTMLAudioElement
  if (playingAudio !== audio) playingAudio?.pause()
  playingAudio = audio
}

function pauseSegmentAudio(taskId: string) {
  if (taskDrawerId.value === taskId && playingAudio?.closest('.segment-results')) {
    playingAudio.pause()
    playingAudio = null
  }
}

function selectTaskPanel(panel: TaskPanel) {
  if (taskPanel.value === panel) return
  pauseSegmentAudio(taskDrawerId.value)
  taskPanel.value = panel
}

function openTaskDrawer(task: VoiceGenerationTask, panel: TaskPanel) {
  detailTask.value = undefined
  taskDrawerId.value = task.id
  void loadTaskDetail()
  taskPanel.value = panel
  taskDrawer.value?.showModal()
  void nextTick(() => taskDrawerHeading.value?.focus())
}

function closeTaskDrawer() {
  pauseSegmentAudio(taskDrawerId.value)
  drawerCopyFeedback.value = ''
  detailRevision++
  detailTask.value = undefined
  taskDrawerId.value = ''
  taskDrawer.value?.close()
}

function closeTaskMenu(restoreFocus = false) {
  if (restoreFocus) taskMenuTrigger?.focus()
  taskMenuId.value = ''
  taskMenuTrigger = null
}

function toggleTaskMenu(id: string, event: MouseEvent) {
  if (taskMenuId.value === id) {
    closeTaskMenu()
    return
  }
  taskMenuId.value = id
  taskMenuTrigger = event.currentTarget as HTMLButtonElement
  void nextTick(() => {
    document.getElementById(`task-menu-${id}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  })
}

function dismissTaskMenu(event: Event) {
  if (taskMenuId.value && event.target instanceof Element &&
    !taskMenuTrigger?.parentElement?.contains(event.target)) closeTaskMenu()
}

function openPlanDrawer() {
  if (submitting.value) return
  newReleaseDateDefault.value = releaseDateFromToday(2)
  drawerError.value = ''
  if (!planDrawer.value?.open) planDrawer.value?.showModal()
  void nextTick(() => planDrawerHeading.value?.focus())
}

async function retrySubtitles(task: VoiceGenerationTask) {
  operatingTaskId.value = task.id
  try {
    const updated = await retryVoiceGenerationSubtitles(task.id)
    tasks.value = tasks.value.map(item => item.id === updated.id ? updated : item)
  } catch (err) {
    notifyError(err, '字幕重试失败')
  } finally {
    operatingTaskId.value = ''
  }
}

async function reconcileCloud(task: VoiceGenerationTask) {
  operatingTaskId.value = task.id
  try {
    const updated = await reconcileVoiceCloudBatch(task.id)
    tasks.value = tasks.value.map(item => item.id === updated.id ? updated : item)
  } catch (err) {
    notifyError(err, '云端任务暂无法核对')
  } finally {
    operatingTaskId.value = ''
  }
}

function closePlanDrawer() {
  if (!submitting.value) planDrawer.value?.close()
}

async function submitTask() {
  if (submitting.value || !!validation.value) return
  submitting.value = true
  drawerError.value = ''
  try {
    let cloudPort: number | undefined
    if (execution.value === 'cloud') {
      const profile = selectedVoice.value
      if (profile?.tts_engine !== 'qwen3_tts' || profile.language !== 'en-US') {
        drawerError.value = '云 GPU 配音需要英文 Qwen3-TTS 音色。'
        return
      }
      cloudPort = (await getDefaultShotConnection())?.port
      if (!cloudPort) {
        drawerError.value = '请先在云 GPU 平台设置默认连接。'
        return
      }
    }
    const task = await createPlanAndGenerateAudio({
      cloud_port: cloudPort,
      track_production: trackProduction.value,
      release_date: newReleaseDate.value,
      title: title.value,
      voice_profile_id: voiceProfileId.value,
      channel_id: channelId.value || null,
      original_transcript: text.value,
      english_mode: englishMode.value,
      output_filename: normalizedFilename.value,
    })
    trackProduction.value = true
    pageRevision++
    newReleaseDateSelection.value = undefined
    title.value = ''
    text.value = ''
    outputFilename.value = ''
    customFilenameOpen.value = false
    tasks.value = [task, ...tasks.value.filter(item => item.id !== task.id)]
    planDrawer.value?.close()
    clearFilters()
    focusHistory()
    void refreshAfterMutation()
    notify({
      title: `已提交 ${taskSegmentCount(task)} 个分段`,
      description: '系统将逐条生成并自动合并完整音频',
      tone: 'success',
    })
  } catch (err) {
    drawerError.value = message(err, '配音任务提交失败，请重试。')
  } finally {
    submitting.value = false
  }
}

// 接口的 queue_position 包含生成中的任务，页面只给等待中的任务编号。
const waitingPositions = computed(() => {
  const waiting = tasks.value.filter(task => task.status === 'queued')
    .sort((a, b) => a.queue_sequence - b.queue_sequence)
  return new Map(waiting.map((task, index) => [task.id, index + 1]))
})

function statusText(task: VoiceGenerationTask) {
  if (task.status === 'running') return '生成中'
  if (task.status === 'queued') {
    const position = waitingPositions.value.get(task.id)
    return position ? `排队第 ${position} 位` : '排队中'
  }
  if (task.status === 'paused') return '已暂停'
  return task.status === 'completed' ? '生成完成' : '生成失败'
}

function replaceTask(task: VoiceGenerationTask) {
  pageRevision++
  tasks.value = tasks.value.map(item => item.id === task.id ? task : item)
}

async function saveTaskDate(id: string, date: string | null) {
  replaceTask(await saveVoiceReleaseDate(id, date))
  void refreshAfterMutation()
}

function openRename(task: VoiceGenerationTask) {
  closeTaskMenu(true)
  renameTaskId.value = task.id
  originalTaskName.value = task.display_name
  taskName.value = task.display_name
  renameError.value = ''
  renameDialog.value?.showModal()
  renameInput.value?.select()
}

function closeRename() {
  if (!renaming.value) renameDialog.value?.close()
}

async function saveTaskName() {
  if (renaming.value || !canRename.value) return
  renaming.value = true
  renameError.value = ''
  try {
    const task = await renameVoiceGenerationTask(renameTaskId.value, taskName.value.trim())
    replaceTask(task)
    renameDialog.value?.close()
    notify({ title: '配音任务已重命名', tone: 'success' })
    void refreshAfterMutation()
  } catch (err) {
    renameError.value = message(err, '重命名失败，请稍后重试。')
  } finally {
    renaming.value = false
  }
}

async function pauseTask(task: VoiceGenerationTask) {
  if (operationBusy.value) return
  operatingTaskId.value = task.id
  try {
    replaceTask(await pauseVoiceGenerationTask(task.id))
    notify({ title: '任务已暂停', description: '恢复后会重新加入队列。', tone: 'success' })
  } catch (err) {
    notifyError(err, '暂停任务失败')
  } finally {
    operatingTaskId.value = ''
    void refreshAfterMutation()
  }
}

async function resumeTask(task: VoiceGenerationTask) {
  if (operationBusy.value) return
  operatingTaskId.value = task.id
  try {
    replaceTask(await resumeVoiceGenerationTask(task.id))
    notify({ title: '任务已重新排队', description: '生成时会复用校验通过的分段。', tone: 'success' })
  } catch (err) {
    notifyError(err, '恢复任务失败')
  } finally {
    operatingTaskId.value = ''
    void refreshAfterMutation()
  }
}

async function deleteTask(task: VoiceGenerationTask) {
  if (operationBusy.value) return
  taskConfirming.value = true
  const confirmed = await confirmAction({
    title: '删除配音任务',
    description: `确定删除“${task.display_name}”吗？`,
    detail: '任务记录将永久删除，已有生成文件会移入系统回收站。' + (task.plan_id ? ' 保存的视频计划可再次提交。' : ''),
    confirmText: '删除任务',
    tone: 'danger',
  })
  taskConfirming.value = false
  if (!confirmed) return
  operatingTaskId.value = task.id
  try {
    await deleteVoiceGenerationTask(task.id)
    pageRevision++
    tasks.value = tasks.value.filter(item => item.id !== task.id)
    removeSelectedTaskIds([task.id])
    delete segmentPages.value[task.id]
    if (taskSearch.value === task.id) clearFilters()
    notify({ title: '任务已删除', description: '生成文件（如有）已移入系统回收站。', tone: 'success' })
  } catch (err) {
    notifyError(err, '删除任务失败')
  } finally {
    operatingTaskId.value = ''
    void refreshAfterMutation()
  }
}

async function deleteSelectedTasks() {
  if (operationBusy.value || !selectedTaskCount.value) return
  const ids = [...selectedTaskIds.value]
  taskConfirming.value = true
  const confirmed = await confirmAction({
    title: '批量删除配音任务',
    description: `确定删除选中的 ${ids.length} 个配音任务吗？`,
    detail: '任务记录将永久删除，已有生成文件会移入系统回收站。保存的视频计划可再次提交。',
    confirmText: '批量删除',
    tone: 'danger',
  })
  taskConfirming.value = false
  if (!confirmed) return
  batchDeleting.value = true
  try {
    const result = await batchDeleteVoiceGenerationTasks(ids)
    const deletedSet = new Set(result.deleted)
    if (deletedSet.size) {
      pageRevision++
      tasks.value = tasks.value.filter(item => !deletedSet.has(item.id))
      for (const id of deletedSet) delete segmentPages.value[id]
      if (deletedSet.has(taskSearch.value)) clearFilters()
      removeSelectedTaskIds(result.deleted)
    }
    if (result.failed.length) {
      notify({
        title: `已删除 ${result.deleted.length} 个任务，${result.failed.length} 个失败`,
        description: result.failed[0].error,
        tone: result.deleted.length ? 'warning' : 'danger',
      })
    } else {
      notify({
        title: `已删除 ${result.deleted.length} 个配音任务`,
        description: '生成文件（如有）已移入系统回收站。',
        tone: 'success',
      })
    }
  } catch (err) {
    notifyError(err, '批量删除任务失败')
  } finally {
    batchDeleting.value = false
    void refreshAfterMutation()
  }
}

const formatDate = (value: string | null) => value ? new Date(value).toLocaleString() : '—'
function transcriptCount(text: string, language: VoiceGenerationTask['language']) {
  if (language === 'en-US') {
    const words = text.match(/(?:[a-z]\.){2,}|\d+(?:[.,]\d+)+|[\p{L}\p{N}]+(?:['’-][\p{L}\p{N}]+)*/giu)
    return `${words?.length ?? 0} 词`
  }
  return `${text.match(/[\p{L}\p{N}]/gu)?.length ?? 0} 字`
}

function formatDuration(value: number | null | undefined) {
  if (value === null || value === undefined) return '—'
  const seconds = Number(value)
  if (!Number.isFinite(seconds) || seconds < 0) return '—'
  const rounded = Math.round(seconds)
  const hours = Math.floor(rounded / 3600)
  const minutes = Math.floor((rounded % 3600) / 60)
  const remainingSeconds = rounded % 60
  const clock = `${String(minutes).padStart(2, '0')}:${String(remainingSeconds).padStart(2, '0')}`
  return hours ? `${String(hours).padStart(2, '0')}:${clock}` : clock
}

watch([taskSearch, statusFilter, releaseDateFilter, pageSize], () => { taskPage.value = 1 })
watch([taskSearch, statusFilter, releaseDateFilter, pageSize, taskPage], () => { historyPanel.value?.scrollTo(0, 0) }, { flush: 'post' })
watch(pagedTasks, value => {
  if (taskMenuId.value && !value.some(task => task.id === taskMenuId.value)) closeTaskMenu()
})
watch(drawerTask, task => {
  if (!task && taskDrawerId.value) closeTaskDrawer()
  else if (task && taskPanel.value === 'segments' && !taskSegmentCount(task)) selectTaskPanel('details')
})
watch(totalPages, value => { if (taskPage.value > value) taskPage.value = value })

onBeforeRouteLeave(async () => {
  if (submitting.value) return false
  if (!title.value.trim() && !text.value.trim() && !outputFilename.value.trim() && newReleaseDateSelection.value === undefined) return true
  const drawerWasOpen = planDrawer.value?.open
  const previousTask = drawerTask.value
  const previousPanel = taskPanel.value
  closePlanDrawer()
  if (previousTask) closeTaskDrawer()
  const confirmed = await confirmAction({
    title: '视频计划尚未保存',
    description: '离开后，当前填写的视频计划会丢失。',
    confirmText: '离开页面',
    tone: 'danger',
  })
  if (!confirmed) {
    if (drawerWasOpen) openPlanDrawer()
    else if (previousTask && tasks.value.some(task => task.id === previousTask.id)) openTaskDrawer(previousTask, previousPanel)
  }
  return confirmed
})

function protectDraft(event: BeforeUnloadEvent) {
  if (submitting.value || title.value.trim() || text.value.trim() || outputFilename.value.trim() || newReleaseDateSelection.value !== undefined) {
    event.preventDefault()
    event.returnValue = true
  }
}

function refreshOnReturn() {
  if (document.hidden) return
  releaseCalendar.value = new Date()
  void refreshTasks()
  void loadVoices()
}

async function openLinkedTask() {
  const id = route.query.task
  if (typeof id === 'string' && id) revealTask(id)
  await refreshTasks(true)
}

watch(() => route.query.task, () => { if (mounted) void openLinkedTask() })

onMounted(() => {
  mounted = true
  void loadVoices()
  void openLinkedTask()
  pollTimer = window.setInterval(() => {
    if (document.hidden) return
    releaseCalendar.value = new Date()
    if (activeCount.value || subtitlesPending.value || taskError.value) void refreshTasks(false, !taskError.value)
  }, 2500)
  document.addEventListener('pointerdown', dismissTaskMenu)
  document.addEventListener('focusin', dismissTaskMenu)
  document.addEventListener('visibilitychange', refreshOnReturn)
  window.addEventListener('beforeunload', protectDraft)
})
onBeforeUnmount(() => {
  mounted = false
  playingAudio?.pause()
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
  document.removeEventListener('pointerdown', dismissTaskMenu)
  document.removeEventListener('focusin', dismissTaskMenu)
  document.removeEventListener('visibilitychange', refreshOnReturn)
  window.removeEventListener('beforeunload', protectDraft)
})
</script>

<template>
  <section class="voice-page taf-list-view">
    <header class="taf-view-heading taf-compact-heading taf-list-heading">
      <h1>配音生成</h1>
      <ListStatusTabs :pending="!lastUpdatedAt && !tasks.length" v-model="statusFilter" :labels="statusLabels" :counts="statusCounts" label="配音任务状态" panel-id="voice-results" />
      <div class="taf-toolbar taf-list-toolbar">
        <SearchField v-model="taskSearch" label="搜索配音任务" placeholder="搜索标题、文件、音色、逐字稿或任务 ID" />
        <ReleaseDateFilter v-model="releaseDateFilter" :records="tasks" />
        <button v-if="taskSearch || statusFilter !== 'all' || releaseDateFilter" class="taf-list-action" type="button" aria-label="清除筛选" title="清除筛选" @click="clearFilters">
          <X :size="15" aria-hidden="true" /><span>清除筛选</span>
        </button>
        <button class="taf-list-action" type="button" aria-label="刷新" title="刷新" :disabled="loading" @click="refreshTasks(true)">
          <RefreshCw :size="15" aria-hidden="true" /><span>刷新</span>
        </button>
        <button class="taf-list-action primary" type="button" aria-label="新建视频计划" title="新建视频计划" aria-haspopup="dialog" @click="openPlanDrawer()">
          <Plus :size="16" aria-hidden="true" /><span>新建视频计划</span>
        </button>
      </div>
    </header>

    <div id="voice-results" ref="historyPanel" class="taf-list-scroll" role="tabpanel" :aria-labelledby="`voice-results-status-${statusFilter}`" tabindex="0">
      <div v-if="!lastUpdatedAt && tasks.length && loading" class="taf-sync-banner" role="status">正在核对上次保存的配音记录…</div>
      <div v-if="searchError" class="taf-sync-banner is-warning" role="status">{{ searchError }}</div>
      <div v-if="taskError" class="inline-message warning" role="status">
        <span>{{ lastUpdatedAt || tasks.length ? '刷新失败，正在显示上次获取的记录。' : '暂时无法加载生成记录。' }} {{ taskError }}</span>
        <button class="voice-button" type="button" :disabled="loading" @click="refreshTasks(true)">
          <RefreshCw :class="{ spin: loading }" :size="15" /> {{ loading ? '重试中' : '重试' }}
        </button>
      </div>
      <ListSkeleton v-if="!tasks.length && loading && !taskError" label="正在加载生成记录…" />
      <ListEmpty v-else-if="!tasks.length && !taskError" :icon="EmptyIcon" title="还没有配音任务"
        action="创建第一个计划" @action="openPlanDrawer()">
        选择音色并粘贴逐字稿，生成后可在这里试听配音、下载音频和字幕。
      </ListEmpty>
      <div v-else-if="tasks.length && !pagedTasks.length" class="empty" role="status">
        <span>没有符合筛选条件的配音任务。</span>
        <button class="voice-button compact" type="button" @click="clearFilters">清除全部筛选</button>
      </div>
      <div v-else class="task-list" :inert="!lastUpdatedAt">
        <article v-for="task in pagedTasks" :key="task.id" class="task-card" :class="{ selected: taskDrawerId === task.id, checked: isTaskSelected(task.id) }">
          <header class="task-heading">
            <label class="task-select" :title="task.status === 'running' ? '生成中的任务需先暂停后再删除' : `选择 ${task.display_name}`">
              <input type="checkbox" :aria-label="`选择配音任务 ${task.display_name}`"
                :checked="isTaskSelected(task.id)" :disabled="operationBusy || task.status === 'running'"
                @change="toggleTaskSelection(task.id, ($event.target as HTMLInputElement).checked)" />
            </label>
            <div class="task-title">
              <h3 :title="task.display_name">{{ task.display_name }}</h3>
              <p><strong>{{ task.execution === 'cloud' ? '云 GPU' : '本地' }}</strong> · {{ task.voice_profile_name }} · {{ voiceTagText(task.tts_engine, task.language) }} · {{ taskSegmentCount(task) }} 段
                · <strong title="本次执行从开始到结束的耗时，不含开始前排队">TTS 总耗时 {{ generationTime(task, releaseCalendar) }}</strong>
              </p>
            </div>
            <div class="task-badges">
              <button type="button" class="taf-release-tag taf-release-edit" title="设置发布日期"
                :aria-label="`${task.display_name}的发布日期${task.release_date ? ` ${task.release_date}` : '未设置'}，点击编辑`"
                :data-tone="task.release_date ? productionReleaseTone(task.release_date, releaseCalendar) : undefined"
                @click="releaseDateDialog?.open(task.id, task.display_name, task.release_date)">{{ task.release_date || '设置日期' }}</button>
              <span class="taf-status" :data-status="task.status">
                <Loader2 v-if="task.status === 'running'" class="spin" :size="15" /><Clock3 v-else-if="task.status === 'queued'" :size="15" /><Pause v-else-if="task.status === 'paused'" :size="15" /><CheckCircle2 v-else-if="task.status === 'completed'" :size="15" /><XCircle v-else :size="15" />
                {{ statusText(task) }}
              </span>
            </div>
          </header>

          <div v-if="task.status === 'running'" class="voice-generation-progress">
            <div>
              <span>{{ task.completed_segments == null ? '正在准备配音' : task.completed_segments === taskSegmentCount(task) ? '正在检查并合并音频' : '分段配音进度' }}</span>
              <strong v-if="task.completed_segments != null">{{ task.completed_segments }} / {{ taskSegmentCount(task) }} 段</strong>
            </div>
            <div v-if="task.cloud_state === 'remote' && samples[task.id]">
              <span v-if="samples[task.id].completed != null">本批已生成 {{ samples[task.id].completed }} 段</span>
              <span v-if="samples[task.id].shared_total">联合批次 {{ samples[task.id].shared_total }} 段<template v-if="samples[task.id].shared_size">，正在推理 {{ samples[task.id].shared_size }} 段</template></span>
              <span v-else-if="samples[task.id].size">正在同时推理 {{ samples[task.id].size }} 段</span>
              <span v-if="samples[task.id].gpu != null">GPU 利用率 {{ samples[task.id].gpu }}%</span>
            </div>
            <progress :value="task.completed_segments ?? undefined" :max="taskSegmentCount(task) || 1"
              :aria-label="task.completed_segments == null ? '正在准备配音' : '已生成配音分段'" />
          </div>

          <div v-else-if="task.status === 'queued' || task.status === 'paused'" class="task-waiting">
            <Clock3 v-if="task.status === 'queued'" :size="18" /><Pause v-else :size="18" />
            {{ task.status === 'queued' ? '任务已加入生成队列' : '任务已暂停，可从卡片恢复' }}
            <span v-if="task.completed_segments">已生成 {{ task.completed_segments }} / {{ taskSegmentCount(task) }} 段</span>
          </div>

          <details v-if="task.error_message" class="disclosure task-error">
            <summary>{{ task.status === 'failed' ? '查看失败原因' : '查看任务提示' }}</summary>
            <p>{{ task.error_message }}</p>
            <button class="voice-button compact" type="button" @click="copyText(`任务 ID: ${task.id}\n${task.error_message}`, '错误内容已复制')"><Copy :size="14" /> 复制诊断信息</button>
          </details>

          <div v-if="task.cloud_message" class="task-waiting" role="status">
            {{ task.cloud_message }}
            <button v-if="task.cloud_state === 'submission_unknown'" class="voice-button compact" type="button"
              :disabled="operationBusy" @click="reconcileCloud(task)">核对云端批次</button>
          </div>

          <div v-if="task.status === 'completed' && task.audio_url" class="full-audio">
            <div class="full-audio-info">
              <strong>完整音频 · {{ formatDuration(task.duration) }}</strong>
            </div>
            <audio controls preload="none" :aria-label="`试听 ${task.output_filename}`" :src="voiceGenerationAudioUrl(task)"
              @play="audioStarted" @error="audioErrors[task.id] = true" @loadedmetadata="delete audioErrors[task.id]" />
            <a class="voice-button compact" :href="voiceGenerationAudioUrl(task, true)"><Download :size="15" /> 下载 WAV</a>
            <small v-if="audioErrors[task.id]" class="invalid audio-error">无法播放完整音频，请检查文件是否仍在配音目录。</small>
            <div class="subtitle-actions">
              <a v-if="task.subtitle_url" class="voice-button compact" :href="voiceGenerationSubtitleUrl(task)"><Download :size="15" /> 下载 SRT</a>
              <span v-else-if="task.subtitle_status === 'pending' || task.subtitle_status === 'cloud_queued'" class="subtitle-status" role="status"><Loader2 class="spin" :size="15" /> 正在生成口播字幕…</span>
              <span v-else-if="task.subtitle_status !== 'failed'" class="subtitle-status">无口播字幕</span>
            </div>
          </div>

          <details v-if="task.subtitle_status === 'failed' && !task.subtitle_url" class="disclosure task-error">
            <summary>口播字幕生成失败</summary>
            <p>{{ task.subtitle_error }}</p>
            <button class="voice-button compact" type="button" :disabled="!!operatingTaskId" @click="retrySubtitles(task)">重试字幕</button>
          </details>

          <footer class="task-footer">
            <div class="task-controls">
              <div class="task-actions">
                <button v-if="taskSegmentCount(task)"
                  class="voice-button compact" type="button" aria-haspopup="dialog" @click="openTaskDrawer(task, 'segments')">
                  <AudioLines :size="15" /> 分段进度
                </button>
                <button class="voice-button compact" type="button" aria-haspopup="dialog" @click="openTaskDrawer(task, 'details')">
                  <FileText :size="15" /> 任务详情与逐字稿
                </button>
                <button v-if="task.status === 'queued' || task.status === 'running'" class="voice-button compact" type="button" :disabled="operationBusy" @click="pauseTask(task)"><Pause :size="14" /> {{ operatingTaskId === task.id ? '正在处理…' : '暂停' }}</button>
                <button v-if="task.status === 'paused' || task.status === 'failed'" class="voice-button compact" type="button" :disabled="operationBusy" @click="resumeTask(task)"><RotateCcw :size="14" /> {{ operatingTaskId === task.id ? '正在处理…' : task.status === 'failed' ? '重试' : '继续' }}</button>
              </div>
              <time :datetime="task.created_at">创建于 {{ formatDate(task.created_at) }}</time>
              <div class="task-menu" @keydown.esc.stop="closeTaskMenu(true)">
                <button class="voice-button compact square" type="button" :aria-label="`更多操作：${task.display_name}`"
                  :aria-expanded="taskMenuId === task.id" :aria-controls="taskMenuId === task.id ? `task-menu-${task.id}` : undefined"
                  @click="toggleTaskMenu(task.id, $event)"><MoreVertical :size="17" /></button>
                <div v-if="taskMenuId === task.id" :id="`task-menu-${task.id}`" class="task-menu-items">
                  <button class="voice-button" type="button" aria-haspopup="dialog" @click="openRename(task)"><Pencil :size="15" /> 重命名</button>
                  <button class="voice-button" type="button" @click="closeTaskMenu(true); copyText(task.id, '任务 ID 已复制')"><Copy :size="15" /> 复制任务 ID</button>
                  <button class="voice-button" type="button" @click="copyTranscript(task)"><Copy :size="15" /> 复制逐字稿</button>
                  <button v-if="task.status !== 'running'" class="voice-button danger" type="button" :disabled="operationBusy"
                    @click="closeTaskMenu(true); deleteTask(task)"><Trash2 :size="15" /> 删除</button>
                </div>
              </div>
            </div>
          </footer>
        </article>
      </div>
    </div>

    <ListPagination v-if="filteredTasks.length" v-model:page="taskPage" v-model:page-size="pageSize" :pages="totalPages" :total="filteredTasks.length">
      <template #leading>
        <label class="voice-select-all" :class="{ disabled: operationBusy || !lastUpdatedAt || !selectableTaskPageCount }">
          <input
            type="checkbox"
            aria-label="全选本页配音任务"
            :checked="allTaskPageSelected"
            :indeterminate="someTaskPageSelected"
            :disabled="operationBusy || !lastUpdatedAt || !selectableTaskPageCount"
            @change="toggleTaskPage(($event.target as HTMLInputElement).checked)"
          />
          <span>全选本页</span>
        </label>
      </template>
    </ListPagination>
    <BatchActionBar
      v-if="filteredTasks.length && lastUpdatedAt"
      :selected-count="selectedTaskCount"
      :total-selectable-count="selectableTaskAllCount"
      :deleting="operationBusy"
      @select-all="selectAllTasks"
      @clear="clearTaskSelection"
      @delete="deleteSelectedTasks"
    />

    <dialog ref="planDrawer" class="voice-plan-drawer taf-drawer" aria-labelledby="voice-plan-drawer-title"
      @cancel.prevent="closePlanDrawer" @click.self="isDrawerBackdropClick($event) && closePlanDrawer()">
      <header class="plan-drawer-header taf-drawer-header">
        <div>
          <h2 id="voice-plan-drawer-title" ref="planDrawerHeading" tabindex="-1">新建视频计划</h2>
          <p>配置标题、音色与逐字稿，提交后将自动分段并生成配音</p>
        </div>
        <button class="voice-button square compact" type="button" aria-label="关闭视频计划" :disabled="submitting" @click="closePlanDrawer"><X :size="18" /></button>
      </header>
      <form class="drawer-form" @submit.prevent="submitTask()" @keydown.ctrl.enter.prevent="submitTask()" @keydown.meta.enter.prevent="submitTask()">
        <div class="plan-drawer-body plan-content">
          <p v-if="drawerError" class="inline-message warning" role="alert">{{ drawerError }}</p>
          <fieldset class="form-card plan-meta-card" :disabled="submitting">
            <div class="plan-field wide">
              <label for="plan-video-title">视频标题<span class="required-mark" aria-hidden="true">*</span></label>
              <input id="plan-video-title" v-model="title" required maxlength="200" placeholder="输入视频标题，用于任务展示与默认文件名" />
              <div v-if="!showFilenameInput" class="filename-inline-preview">
                <span>输出文件：<code>{{ defaultFilename }}</code></span>
                <button type="button" class="text-action-btn" @click="openCustomFilename">自定义</button>
              </div>
              <div v-else class="filename-custom-box">
                <div class="field-heading">
                  <label for="plan-output-filename">输出文件名</label>
                  <button type="button" class="text-action-btn" @click="resetCustomFilename">恢复默认</button>
                </div>
                <input id="plan-output-filename" ref="filenameInput" v-model="outputFilename" maxlength="200" :placeholder="defaultFilename"
                  :aria-describedby="filenameError ? 'filename-hint' : undefined" :aria-invalid="!!filenameError" />
                <small v-if="filenameError" id="filename-hint" class="invalid">{{ filenameError }}</small>
              </div>
            </div>

            <div class="plan-field wide">
              <span id="execution-label" class="field-label">TTS 执行位置</span>
              <div class="execution-switch" role="radiogroup" aria-labelledby="execution-label">
                <button type="button" role="radio" :aria-checked="execution === 'local'"
                  class="execution-option" :class="{ active: execution === 'local' }" @click="execution = 'local'">
                  <Cpu :size="16" aria-hidden="true" />
                  <span>
                    <strong>本地配音</strong>
                    <small>本机推理，支持全部音色</small>
                  </span>
                </button>
                <button type="button" role="radio" :aria-checked="execution === 'cloud'"
                  class="execution-option" :class="{ active: execution === 'cloud' }" @click="execution = 'cloud'">
                  <Cloud :size="16" aria-hidden="true" />
                  <span>
                    <strong>云 GPU 配音</strong>
                    <small>英文 Qwen3-TTS 加速</small>
                  </span>
                </button>
              </div>
            </div>

            <div class="plan-fields-row">
              <div class="plan-field">
                <div class="field-heading">
                  <label for="voice-profile">参考音色<span class="required-mark" aria-hidden="true">*</span></label>
                  <RouterLink to="/voices" class="text-action-link">音色中心</RouterLink>
                </div>
                <select id="voice-profile" v-model="voiceProfileId" required :disabled="!voices.length" :aria-invalid="cloudVoiceIncompatible">
                  <option value="" disabled>{{ voiceLoading && !voices.length ? '正在加载音色…' : voices.length ? '请选择参考音色' : '暂无可用音色' }}</option>
                  <option v-for="voice in voices" :key="voice.id" :value="voice.id">{{ voice.name }} · {{ voiceTagText(voice.tts_engine, voice.language) }}</option>
                </select>
                <div v-if="voiceError" class="inline-message warning" role="status">
                  <span>{{ voiceError }}</span><button class="voice-button compact" type="button" @click="loadVoices">重试</button>
                </div>
                <small v-else-if="!voiceLoading && !voices.length">请先在音色中心创建音色。</small>
              </div>

              <div v-if="channels.length" class="plan-field">
                <div class="field-heading">
                  <label for="voice-channel">所属频道（可选）</label>
                  <RouterLink to="/channels" class="text-action-link">频道管理</RouterLink>
                </div>
                <select id="voice-channel" v-model="channelId">
                  <option value="">不关联频道</option>
                  <option v-for="ch in channels" :key="ch.id" :value="ch.id">
                    {{ ch.name }}{{ ch.voice_profile_id === voiceProfileId ? '（当前音色绑定）' : '' }}{{ ch.auto_trigger_stage1 ? ' · 自动Stage1' : '' }}
                  </option>
                </select>
                <small v-if="matchingChannelsForVoice.length > 1 && !channelId">
                  当前音色被 {{ matchingChannelsForVoice.length }} 个频道共用，如需配音后自动生成分镜请明确选择所属频道。
                </small>
              </div>

              <div class="plan-field">
                <div class="field-heading">
                  <label for="new-plan-release-date">发布日期</label>
                  <span v-if="newReleaseDateLabel" class="date-relative-badge">{{ newReleaseDateLabel }}</span>
                </div>
                <div class="plan-release-stepper">
                  <button class="stepper-btn" type="button" aria-label="上一天" title="上一天"
                    :disabled="!previousReleaseDate" @click="previousReleaseDate && (newReleaseDate = previousReleaseDate)">
                    <ChevronLeft :size="15" aria-hidden="true" />
                  </button>
                  <ReleaseDateInput id="new-plan-release-date" v-model="newReleaseDate" />
                  <button class="stepper-btn" type="button" aria-label="下一天" title="下一天"
                    :disabled="!nextReleaseDate" @click="nextReleaseDate && (newReleaseDate = nextReleaseDate)">
                    <ChevronRight :size="15" aria-hidden="true" />
                  </button>
                </div>
              </div>
            </div>

            <div v-if="cloudVoiceIncompatible" class="compat-banner" role="alert">
              <AlertTriangle :size="15" aria-hidden="true" />
              <div class="compat-body">
                <span>云 GPU 仅支持英文 Qwen3-TTS 音色，当前所选音色不兼容。</span>
                <div class="compat-actions">
                  <button v-if="cloudCompatibleVoices.length" type="button" class="compat-btn primary"
                    @click="voiceProfileId = cloudCompatibleVoices[0].id">选用 {{ cloudCompatibleVoices[0].name }}</button>
                  <button type="button" class="compat-btn" @click="execution = 'local'">改用本地配音</button>
                </div>
              </div>
            </div>
          </fieldset>

          <fieldset class="form-card plan-transcript-card" :disabled="submitting">
            <div class="plan-field">
              <div class="transcript-header">
                <label for="voice-transcript">逐字稿<span class="required-mark" aria-hidden="true">*</span></label>
                <div class="transcript-tools">
                  <div v-if="!isChineseTranscript" class="segment-mode-switch" role="radiogroup" aria-label="逐字稿分段方式">
                    <button type="button" role="radio" :aria-checked="englishMode === 'auto'"
                      class="segment-mode-option" :class="{ active: englishMode === 'auto' }" @click="englishMode = 'auto'">
                      自动分段（250～400 词）
                    </button>
                    <button type="button" role="radio" :aria-checked="englishMode === 'lines'"
                      class="segment-mode-option" :class="{ active: englishMode === 'lines' }" @click="englishMode = 'lines'">
                      按行手动分段
                    </button>
                  </div>
                  <button v-if="text.length" type="button" class="text-action-btn" @click="text = ''">清空</button>
                </div>
              </div>
              <textarea id="voice-transcript" v-model="text" required aria-describedby="transcript-hint transcript-count"
                :aria-invalid="!!previewError" placeholder="粘贴逐字稿，可按自然段换行。" />
              <div class="editor-footer">
                <small id="transcript-hint" :class="{ invalid: !!previewError }">{{ previewError || (isChineseTranscript ? '中文逐字稿会优先按换行和标点自动分段。' : englishMode === 'lines' ? '每个非空行生成一个分段。' : '英文稿用空行区分自然段，自动分段优先保留完整段落。') }}</small>
                <div class="editor-metrics">
                  <small id="transcript-count">{{ isEnglishTranscript ? `${transcriptWordCount.toLocaleString()} 词 · ` : '' }}{{ transcriptLength.toLocaleString() }} 字符</small>
                  <span v-if="previewLoading" class="segment-pill loading"><Loader2 class="spin" :size="12" aria-hidden="true" /> 计算分段…</span>
                  <span v-else-if="currentPreview" class="segment-pill" :class="{ warn: shortSegmentCount > 0 }">共 {{ currentPreview.segments.length }} 段<template v-if="shortSegmentCount"> · {{ shortSegmentCount }} 段偏短</template></span>
                </div>
              </div>
            </div>
            <button v-if="previewCanRetry" class="voice-button compact retry-preview-btn" type="button" @click="previewRevision++">重试分段预览</button>
            <details v-if="currentPreview" class="disclosure segment-preview">
              <summary><ChevronRight :size="15" /> 预览分段 <span>{{ currentPreview.segments.length }} 段</span></summary>
              <ol>
                <li v-for="(segment, index) in currentPreview.segments" :key="index">
                  <span aria-hidden="true">{{ index + 1 }}</span>
                  <div><small>{{ segment.word_count == null ? segment.character_count + " 字符" : segment.word_count + " 词" }}{{ segment.word_count != null && segment.word_count < 250 ? " · 不足 250 词" : "" }}</small><div class="segment-transcript">{{ segment.text }}</div></div>
                </li>
              </ol>
            </details>
          </fieldset>
        </div>

        <div class="plan-drawer-bottom">
          <label class="production-option">
            <input v-model="trackProduction" type="checkbox" role="switch" class="plan-switch" :disabled="submitting" />
            <span class="production-option-copy">
              <strong>同步到制作管理</strong>
              <small>开启后，提交配音时自动建立制作记录</small>
            </span>
          </label>
          <footer class="plan-footer">
            <span id="save-hint" class="footer-status" :data-tone="planFooterStatus.tone">{{ planFooterStatus.text }}</span>
            <div class="plan-footer-actions">
              <button class="voice-button" type="button" :disabled="submitting" @click="closePlanDrawer">取消</button>
              <button class="voice-button primary" type="submit" :disabled="!!validation || submitting"
                :aria-describedby="validation ? 'save-hint' : undefined">
                <Loader2 v-if="submitting" class="spin" :size="16" /><Play v-else :size="16" />
                {{ submitting ? '正在提交…' : execution === 'cloud' ? '云 GPU 生成配音' : '生成配音' }}
              </button>
            </div>
          </footer>
        </div>
      </form>
    </dialog>

    <dialog ref="taskDrawer" class="voice-plan-drawer task-drawer taf-drawer" aria-labelledby="voice-task-drawer-title"
      @cancel.prevent="closeTaskDrawer()" @click.self="isDrawerBackdropClick($event) && closeTaskDrawer()">
      <template v-if="drawerTask">
        <header class="plan-drawer-header taf-drawer-header">
          <div>
            <h2 id="voice-task-drawer-title" ref="taskDrawerHeading" tabindex="-1">{{ drawerTask.display_name }}</h2>
            <p>{{ drawerTask.voice_profile_name }} · {{ voiceTagText(drawerTask.tts_engine, drawerTask.language) }} · {{ taskSegmentCount(drawerTask) }} 段</p>
          </div>
          <button class="voice-button square compact" type="button" aria-label="关闭任务详情" @click="closeTaskDrawer()"><X :size="18" /></button>
        </header>
        <div class="task-drawer-tabs" role="group" aria-label="任务内容">
          <button v-if="taskSegmentCount(drawerTask)"
            class="voice-button" type="button" :aria-pressed="taskPanel === 'segments'" @click="selectTaskPanel('segments')">分段进度</button>
          <button class="voice-button" type="button" :aria-pressed="taskPanel === 'details'" @click="selectTaskPanel('details')">任务详情与逐字稿</button>
        </div>
        <div class="plan-drawer-body">
          <p v-if="detailError" role="alert">{{ detailError }} <button @click="loadTaskDetail">重试</button></p>
          <p v-else-if="!detailTask" role="status">正在读取任务详情…</p>
          <div v-else-if="taskPanel === 'segments'" class="segment-results">
            <div v-for="segment in pagedTaskSegments(drawerTask)" :key="drawerTask.id + '/' + segment.index" class="segment-result">
              <div class="segment-meta">
                <strong>第 {{ segment.index }} 段</strong>
                <small>{{ formatDuration(segment.duration) }}</small>
              </div>
              <details class="segment-text-details">
                <summary>逐字稿 · {{ transcriptCount(segment.text, drawerTask.language) }}</summary>
                <p class="segment-transcript">{{ segment.text }}</p>
              </details>
              <div v-if="segment.audio_url" class="segment-audio">
                <audio controls preload="metadata" :aria-label="`试听第 ${segment.index} 段`" :src="voiceGenerationSegmentAudioUrl(segment)"
                  @play="audioStarted" @error="audioErrors[drawerTask.id + '/' + segment.index] = true" @loadedmetadata="delete audioErrors[drawerTask.id + '/' + segment.index]" />
                <small v-if="audioErrors[drawerTask.id + '/' + segment.index]" class="invalid audio-error">无法播放此分段，请检查文件是否存在。</small>
              </div>
              <small v-else>暂无可下载的分段文件</small>
              <div class="task-actions">
                <a v-if="segment.audio_url" class="voice-button compact" :href="voiceGenerationSegmentAudioUrl(segment, true)" :title="segment.filename"><Download :size="14" /> 下载本段</a>
                <button class="voice-button compact" type="button" :aria-label="`复制第 ${segment.index} 段逐字稿`"
                  @click="copyText(segment.text, `已复制第 ${segment.index} 段逐字稿`)"><Copy :size="14" /> 复制逐字稿</button>
              </div>
            </div>
            <footer v-if="segmentTotalPages(drawerTask) > 1" class="pager">
              <button class="voice-button square" type="button" :disabled="segmentPage(drawerTask) <= 1" aria-label="上一页分段音频" @click="setSegmentPage(drawerTask, segmentPage(drawerTask) - 1)"><ChevronLeft :size="16" /></button>
              <strong>{{ segmentPage(drawerTask) }} / {{ segmentTotalPages(drawerTask) }}</strong>
              <button class="voice-button square" type="button" :disabled="segmentPage(drawerTask) >= segmentTotalPages(drawerTask)" aria-label="下一页分段音频" @click="setSegmentPage(drawerTask, segmentPage(drawerTask) + 1)"><ChevronRight :size="16" /></button>
            </footer>
          </div>
          <div v-else-if="taskPanel === 'details'" class="task-detail">
            <div class="task-actions">
              <p>TTS 总耗时 {{ generationTime(drawerTask, releaseCalendar) }}</p>
              <p class="task-detail-id">任务 ID <code>{{ drawerTask.id }}</code></p>
              <button class="voice-button compact" type="button" @click="copyText(drawerTask.id, '任务 ID 已复制')"><Copy :size="14" /> 复制任务 ID</button>
              <button class="voice-button compact" type="button" @click="copyText(drawerTask.text, '逐字稿已复制')"><Copy :size="14" /> 复制逐字稿</button>
            </div>
            <p class="source-text">{{ drawerTask.text }}</p>
          </div>
        </div>
        <footer v-if="detailTask && (taskPanel === 'segments' || drawerCopyFeedback)" class="task-drawer-footer">
          <span v-if="taskPanel === 'segments'">共 {{ taskSegments(drawerTask).length }} 段 · 已生成配音 {{ formatDuration(drawerTask.duration || taskSegments(drawerTask).reduce((total, segment) => total + (segment.duration ?? 0), 0)) }}</span>
          <span role="status">{{ drawerCopyFeedback }}</span>
        </footer>
      </template>
    </dialog>
    <ReleaseDateDialog ref="releaseDateDialog" :save="saveTaskDate" />
    <dialog ref="renameDialog" class="task-rename-dialog" aria-labelledby="task-rename-title"
      @cancel.prevent="closeRename" @click.self="isDrawerBackdropClick($event) && closeRename()">
      <form @submit.prevent="saveTaskName">
        <h2 id="task-rename-title">重命名配音任务</h2>
        <label for="task-rename-input">任务名称</label>
        <input id="task-rename-input" ref="renameInput" v-model="taskName" required maxlength="200" autofocus
          :readonly="renaming" :aria-describedby="renameError ? 'task-rename-error' : undefined" @input="renameError = ''" />
        <p v-if="renameError" id="task-rename-error" class="invalid" role="alert">{{ renameError }}</p>
        <div class="task-rename-actions">
          <button class="voice-button" type="button" :disabled="renaming" @click="closeRename">取消</button>
          <button class="voice-button primary" type="submit" :disabled="!canRename || renaming">{{ renaming ? '保存中…' : '保存' }}</button>
        </div>
      </form>
    </dialog>
  </section>
</template>
<style scoped>
.plan-drawer-bottom {
  background: #fff;
  border-top: 1px solid var(--voice-border);
  flex-shrink: 0;
}
.production-option {
  align-items: center;
  background: #fafcff;
  border-bottom: 1px solid #edf2f8;
  cursor: pointer;
  display: flex;
  gap: 10px;
  padding: 10px var(--drawer-padding);
  user-select: none;
}
.production-option-copy {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 8px;
  min-width: 0;
}
.production-option-copy strong { font-size: 13px; font-weight: 650; color: var(--voice-text); }
.production-option-copy small { color: var(--voice-muted); font-size: 12px; }
.voice-page dialog input.plan-switch {
  appearance: none;
  -webkit-appearance: none;
  background: #cbd6e4;
  border: 1px solid #bac7d8;
  border-radius: 999px;
  cursor: pointer;
  flex: none;
  height: 20px;
  margin: 0;
  min-height: 20px;
  min-width: 36px;
  padding: 0;
  position: relative;
  transition: background-color .16s ease, border-color .16s ease, box-shadow .16s ease;
  width: 36px;
}
.voice-page dialog input.plan-switch::after {
  background: #fff;
  border-radius: 50%;
  box-shadow: 0 1px 2px rgba(15, 23, 42, .22);
  content: "";
  height: 14px;
  left: 2px;
  position: absolute;
  top: 2px;
  transition: transform .16s ease;
  width: 14px;
}
.voice-page dialog input.plan-switch:checked {
  background: var(--primary);
  border-color: var(--primary);
}
.voice-page dialog input.plan-switch:checked::after { transform: translateX(16px); }
.voice-page dialog input.plan-switch:focus-visible {
  box-shadow: 0 0 0 3px rgba(7, 91, 245, .2);
  outline: none;
}
.voice-page dialog input.plan-switch:disabled { cursor: wait; opacity: .55; }
.voice-page {
  --voice-text: #192537;
  --voice-muted: #53647b;
  --voice-border: #dce5ef;
  --voice-accent: #145bd7;
  --voice-panel-padding: 11px 13px;
  --voice-inset: #f3f6fc;
  color: var(--voice-text);
  container-type: inline-size;
  min-width: 0;
}
.voice-plan-drawer { --drawer-width: 700px; --drawer-padding: clamp(14px, 2vw, 26px); }
.voice-plan-drawer[open] { animation: plan-drawer-slide .18s ease-out; display: flex; flex-direction: column; }
.task-rename-dialog {
  background: #fff;
  border: 1px solid var(--voice-border);
  border-radius: 16px;
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.22);
  box-sizing: border-box;
  color: var(--voice-text);
  padding: 24px;
  width: min(420px, calc(100% - 32px));
}
.task-rename-dialog::backdrop {
  background: rgba(15, 23, 42, 0.4);
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
}
.task-rename-dialog form { display: grid; gap: 12px; }
.task-rename-dialog h2 { font-size: 20px; margin: 0 0 4px; }
.task-rename-dialog p { margin: 0; }
.task-rename-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 4px; }
@keyframes plan-drawer-slide { from { transform: translateX(100%); } }
.plan-drawer-header > div { min-width: 0; overflow-wrap: anywhere; }
.plan-drawer-header h2 { font-size: 20px; letter-spacing: -.01em; margin: 0; }
.plan-drawer-header p { color: var(--voice-muted); font-size: 12px; margin: 4px 0 0; }
.drawer-form { display: flex; flex: 1; flex-direction: column; min-height: 0; }
.plan-drawer-body {
  background: #f6f8fc;
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 16px var(--drawer-padding) 20px;
}
.plan-content { display: flex; flex-direction: column; gap: 14px; }
.plan-content > * { flex-shrink: 0; }
.plan-drawer-body > .inline-message { margin: 0; }
.form-card {
  background: #fff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, .03);
  margin: 0;
  min-width: 0;
  padding: 16px;
}
.plan-meta-card { display: grid; gap: 14px; }
.plan-fields-row { display: grid; gap: 14px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.plan-field { align-content: start; display: grid; gap: 6px; min-width: 0; }
.plan-field.wide { grid-column: 1 / -1; }
.plan-field > span.field-label,
.plan-field > label,
.field-heading label,
.transcript-header label { color: var(--voice-text); font-size: 13px; font-weight: 650; }
.required-mark { color: #d74855; margin-inline-start: 3px; }
.field-heading,
.transcript-header,
.editor-footer { align-items: center; display: flex; flex-wrap: wrap; gap: 6px 12px; justify-content: space-between; }
.text-action-link,
.text-action-btn {
  background: none;
  border: 0;
  color: var(--primary);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  min-height: auto;
  padding: 0;
  text-decoration: none;
}
.text-action-link:hover,
.text-action-btn:hover { color: var(--primary-hover); text-decoration: underline; }
.filename-inline-preview {
  align-items: center;
  color: var(--voice-muted);
  display: flex;
  flex-wrap: wrap;
  font-size: 12px;
  gap: 6px 10px;
  margin-top: 2px;
}
.filename-inline-preview code {
  background: #f1f5fb;
  border-radius: 5px;
  color: #2c4260;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11.5px;
  padding: 1px 6px;
}
.filename-custom-box {
  background: #f8fafd;
  border: 1px solid #e4ebf4;
  border-radius: 9px;
  display: grid;
  gap: 6px;
  margin-top: 4px;
  padding: 10px 12px;
}
.execution-switch {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.execution-option {
  align-items: flex-start;
  background: #f8fafd;
  border: 1px solid #d9e2ee;
  border-radius: 10px;
  color: var(--voice-text);
  cursor: pointer;
  display: flex;
  gap: 10px;
  min-height: 0;
  padding: 10px 12px;
  text-align: left;
  transition: background-color .15s ease, border-color .15s ease, box-shadow .15s ease;
}
.execution-option > svg { color: var(--voice-muted); flex: none; margin-top: 2px; }
.execution-option > span { display: grid; gap: 2px; min-width: 0; }
.execution-option strong { font-size: 13px; font-weight: 650; line-height: 1.3; }
.execution-option small { color: var(--voice-muted); font-size: 11.5px; line-height: 1.35; }
.execution-option:hover:not(.active) { background: #f1f6fd; border-color: #b7cae6; }
.execution-option.active {
  background: var(--primary-soft);
  border-color: var(--primary);
  box-shadow: inset 0 0 0 1px rgba(7, 91, 245, .15);
}
.execution-option.active > svg,
.execution-option.active strong { color: var(--primary); }
.date-relative-badge {
  background: #eef3fb;
  border-radius: 999px;
  color: #35527a;
  font-size: 11px;
  font-weight: 600;
  padding: 1px 8px;
}
.plan-release-stepper {
  align-items: stretch;
  background: #fff;
  border: 1px solid #cfdbe9;
  border-radius: 8px;
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr) 34px;
  min-height: 40px;
  overflow: hidden;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.plan-release-stepper:focus-within {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(7, 91, 245, .14);
}
.plan-release-stepper .stepper-btn {
  align-items: center;
  background: #f8fafd;
  border: 0;
  color: #3b5170;
  cursor: pointer;
  display: inline-flex;
  justify-content: center;
  min-height: 38px;
  padding: 0;
  transition: background-color .14s ease, color .14s ease;
}
.plan-release-stepper .stepper-btn:first-child { border-inline-end: 1px solid #e2e9f2; }
.plan-release-stepper .stepper-btn:last-child { border-inline-start: 1px solid #e2e9f2; }
.plan-release-stepper .stepper-btn:hover:not(:disabled) { background: #ebf2ff; color: var(--primary); }
.plan-release-stepper .stepper-btn:disabled { cursor: not-allowed; opacity: .4; }
.voice-page dialog .plan-release-stepper input[type="date"] {
  border: 0;
  border-radius: 0;
  box-shadow: none;
  min-height: 38px;
  outline: none;
  padding: 6px 8px;
  text-align: center;
}
.compat-banner {
  align-items: flex-start;
  background: #fff8ed;
  border: 1px solid #f0d4a8;
  border-radius: 9px;
  color: #7c4d12;
  display: flex;
  font-size: 12.5px;
  gap: 8px;
  padding: 10px 12px;
}
.compat-banner > svg { flex: none; margin-top: 2px; color: #b8750b; }
.compat-body { display: grid; gap: 8px; min-width: 0; }
.compat-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.compat-btn {
  background: #fff;
  border: 1px solid #e5c38b;
  border-radius: 6px;
  color: #6b410d;
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  min-height: 28px;
  padding: 3px 10px;
}
.compat-btn:hover { background: #fff3dc; }
.compat-btn.primary {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
}
.compat-btn.primary:hover { background: var(--primary-hover); }
.plan-transcript-card { display: grid; gap: 10px; }
.transcript-tools { align-items: center; display: flex; flex-wrap: wrap; gap: 8px 10px; }
.segment-mode-switch {
  background: #f1f5fb;
  border: 1px solid #d9e2ee;
  border-radius: 8px;
  display: inline-flex;
  gap: 2px;
  padding: 2px;
}
.segment-mode-option {
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  color: var(--voice-muted);
  cursor: pointer;
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.3;
  min-height: 26px;
  padding: 3px 10px;
  transition: background-color .15s ease, border-color .15s ease, color .15s ease, box-shadow .15s ease;
}
.segment-mode-option:hover:not(.active):not(:disabled) { color: var(--voice-text); }
.segment-mode-option.active {
  background: #fff;
  border-color: #c7d7ee;
  box-shadow: 0 1px 2px rgba(15, 23, 42, .06);
  color: var(--primary);
}
.segment-mode-option:disabled { cursor: not-allowed; opacity: .55; }
.editor-metrics { align-items: center; display: flex; flex-wrap: wrap; gap: 8px; }
.segment-pill {
  align-items: center;
  background: #eef4ff;
  border-radius: 999px;
  color: #164eae;
  display: inline-flex;
  font-size: 11.5px;
  font-weight: 600;
  gap: 4px;
  padding: 2px 9px;
}
.segment-pill.loading { background: #f1f5f9; color: var(--voice-muted); }
.segment-pill.warn { background: #fff4e0; color: #8c550b; }
.retry-preview-btn { justify-self: start; }
.voice-page dialog :is(input:not([type="checkbox"]):not([type="radio"]), select, textarea) {
  background: #fff;
  border: 1px solid #cfdbe9;
  border-radius: 8px;
  color: var(--voice-text);
  font: inherit;
  font-size: 14px;
  min-height: 40px;
  min-width: 0;
  padding: 8px 11px;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.plan-field :is(input:not([type="checkbox"]):not([type="radio"]), select, textarea) { width: 100%; }
.voice-page dialog :is(input:not([type="checkbox"]):not([type="radio"]), select, textarea):focus-visible {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(7, 91, 245, .14);
  outline: none;
}
.voice-page dialog :is(input, textarea)::placeholder { color: #7a8ba3; }
.voice-page dialog textarea { line-height: 1.65; min-height: 196px; resize: vertical; }
.voice-page :is(dialog, .task-card) :is(button, a, summary, audio, h2):focus-visible { outline: 2px solid var(--voice-accent); outline-offset: 2px; }
.voice-page [aria-invalid="true"] { border-color: #d74855; }
.voice-page small { color: var(--voice-muted); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.voice-page .invalid { color: #a61f38; }
.editor-footer small:last-child,
#transcript-count { font-variant-numeric: tabular-nums; }
.voice-button {
  align-items: center;
  background: #fff;
  border: 1px solid #ced9e7;
  border-radius: 7px;
  color: #2c4260;
  cursor: pointer;
  display: inline-flex;
  flex-shrink: 0;
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  gap: 5px;
  justify-content: center;
  min-height: 32px;
  padding: 4px 11px;
  text-decoration: none;
  transition: background-color .14s ease, border-color .14s ease, color .14s ease;
}
.voice-button:hover:not(:disabled) { background: #eef5ff; border-color: #aac3ea; color: #164eae; }
.voice-button:disabled, .voice-page select:disabled { cursor: not-allowed; opacity: .55; }
.voice-button.primary { background: var(--primary); border-color: var(--primary); color: #fff; min-height: 34px; padding-inline: 14px; }
.voice-button.primary:hover:not(:disabled) { background: var(--primary-hover); border-color: var(--primary-hover); color: #fff; }
.voice-button.compact { min-height: 26px; padding: 2px 8px; font-size: 12px; }
.voice-button.square { min-width: 28px; padding: 3px; }
.voice-button.danger { color: #a61f38; }
.voice-button.danger:hover:not(:disabled) { background: #fff1f2; border-color: #e8aab5; color: #93162e; }
.plan-footer {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 10px 14px;
  justify-content: space-between;
  padding: 12px var(--drawer-padding) 16px;
}
.footer-status {
  color: var(--voice-muted);
  font-size: 12.5px;
  line-height: 1.4;
  min-width: 0;
}
.footer-status[data-tone="ready"] { color: var(--success); font-weight: 600; }
.footer-status[data-tone="warning"] { color: var(--warning); font-weight: 600; }
.footer-status[data-tone="error"] { color: #a61f38; font-weight: 600; }
.plan-footer-actions {
  align-items: center;
  display: flex;
  gap: 8px;
  margin-inline-start: auto;
}
.plan-footer .voice-button { min-height: 40px; }
.inline-message { align-items: center; border: 1px solid #f0d4a8; border-radius: 8px; display: flex; font-size: 13px; gap: 8px; justify-content: space-between; margin-block: 8px; overflow-wrap: anywhere; padding: 9px 12px; }
.warning { background: #fff8ed; color: #79501c; }

.empty {
  align-items: center;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  color: var(--voice-muted);
  display: flex;
  flex-wrap: wrap;
  font-size: 14px;
  gap: 12px;
  justify-content: center;
  padding: 28px 18px;
  text-align: center;
}
.task-list { align-items: start; display: grid; gap: 9px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.task-card {
  background: #fff;
  border: 1px solid var(--voice-border);
  border-radius: 11px;
  box-shadow: 0 1px 5px rgba(15, 23, 42, .03);
  container-type: inline-size;
  display: flex;
  flex-direction: column;
  gap: 9px;
  min-width: 0;
  padding: var(--voice-panel-padding);
  position: relative;
  transition: border-color .15s ease, box-shadow .15s ease, background-color .15s ease;
}
.task-card:hover {
  border-color: #c5d6ec;
  box-shadow: 0 4px 14px rgba(15, 23, 42, .06);
}
.task-card.selected { border-color: var(--voice-accent); box-shadow: 0 0 0 1px rgba(7, 91, 245, .14), 0 6px 18px rgba(7, 91, 245, .08); }
.task-card.checked { border-color: #93b4e5; background: #f4f8ff; }
.task-card:has(.task-menu-items) { z-index: 1; }
.task-heading { align-items: flex-start; display: flex; flex-wrap: wrap; gap: 6px 10px; justify-content: space-between; }
.task-select { align-items: center; cursor: pointer; display: inline-flex; flex: none; padding-top: 2px; }
.task-select input { accent-color: var(--primary); cursor: pointer; height: 15px; margin: 0; width: 15px; }
.task-select input:disabled { cursor: not-allowed; opacity: .45; }
.task-badges { align-items: center; display: flex; gap: 5px; margin-inline-start: auto; }
.task-title { flex: 1 1 150px; min-width: 0; overflow-wrap: anywhere; }
.task-title h3 { font-size: 14px; line-height: 1.3; margin: 0; }
.task-title p { color: var(--voice-muted); font-size: 11.5px; margin: 2px 0 0; }
.voice-generation-progress, .task-waiting {
  background: var(--voice-inset);
  border-radius: 8px;
  min-height: 44px;
  padding: 8px 10px;
}
.voice-generation-progress { align-content: center; display: grid; gap: 4px; }
.task-waiting { align-items: center; color: var(--voice-muted); display: flex; font-size: 13px; gap: 8px; justify-content: center; }
.voice-generation-progress > div { color: #234475; display: flex; flex-wrap: wrap; font-size: 13px; gap: 4px 10px; justify-content: space-between; }
.voice-generation-progress strong { font-variant-numeric: tabular-nums; }
.voice-generation-progress progress { accent-color: var(--voice-accent); display: block; height: 8px; width: 100%; }
.task-footer { color: var(--voice-muted); display: grid; font-size: 12px; gap: 4px; }
.task-controls { align-items: center; display: flex; flex-wrap: wrap; gap: 6px 8px; }
.task-controls time { margin-inline-start: auto; }
.task-actions, .pager { align-items: center; display: flex; flex-wrap: wrap; gap: 7px; }
.task-menu { flex-shrink: 0; position: relative; }
.task-menu > button[aria-expanded="true"] { border-color: var(--voice-accent); color: var(--voice-accent); }
.task-menu-items {
  background: #fff;
  border: 1px solid var(--voice-border);
  border-radius: 10px;
  box-shadow: 0 8px 22px #19253724;
  inset-inline-end: 0;
  min-width: 148px;
  padding: 4px;
  position: absolute;
  top: calc(100% + 4px);
  z-index: 2;
}
.task-menu-items .voice-button { border-color: transparent; justify-content: flex-start; width: 100%; }
.task-drawer-tabs { display: flex; flex-wrap: wrap; gap: 6px; padding: 0 var(--drawer-padding) 14px; }
.task-drawer-tabs button[aria-pressed="true"] { background: #e3edff; border-color: #cbdcf9; color: #164eae; }
.task-drawer-footer { border-top: 1px solid var(--voice-border); color: var(--voice-muted); display: flex; flex-wrap: wrap; font-size: 13px; gap: 6px 14px; padding: 14px var(--drawer-padding); }
.pager { justify-content: flex-end; }
.pager strong { color: var(--voice-muted); font-size: 12px; min-width: 44px; text-align: center; }

.disclosure { min-width: 0; }
.disclosure summary { color: #2c4260; cursor: pointer; font-size: 13px; font-weight: 650; min-height: 32px; padding: 6px 2px; }
.disclosure summary span { color: var(--voice-muted); font-size: 12px; font-weight: 500; margin-inline-start: auto; }
.disclosure p, .disclosure ol { color: var(--voice-muted); font-size: 13px; margin: 6px 0; overflow-wrap: anywhere; }
.segment-preview { border-top: 1px solid #edf2f8; padding-top: 8px; }
.segment-preview summary { align-items: center; display: flex; gap: 6px; list-style: none; }
.segment-preview summary::-webkit-details-marker { display: none; }
.segment-preview[open] summary svg { transform: rotate(90deg); }
.segment-preview ol { display: grid; gap: 6px; list-style: none; max-height: 220px; overflow: auto; padding: 0; }
.segment-preview li { align-items: start; background: var(--voice-inset); border-radius: 8px; display: grid; gap: 8px; grid-template-columns: auto minmax(0, 1fr); padding: 7px 8px; }
.segment-preview li span { background: #e3edff; border-radius: 5px; color: #164eae; min-width: 22px; text-align: center; }
.task-error { background: #fff4f5; border: 1px solid #f2cbd2; border-radius: 8px; padding: 0 10px 4px; }
.task-error summary { color: #a61f38; }
.task-error p { max-height: 220px; overflow: auto; white-space: pre-wrap; }
.task-detail { border: 1px solid var(--voice-border); border-radius: 12px; padding: 14px; }
.task-detail-id { color: var(--voice-muted); font-size: 13px; margin: 0; min-width: 0; overflow-wrap: anywhere; }
.task-detail code { user-select: all; }
.source-text, .segment-transcript { font-size: 14px; line-height: 1.65; margin: 0; overflow-wrap: anywhere; white-space: pre-wrap; }
.source-text { border-top: 1px solid var(--voice-border); margin-top: 12px; padding-top: 12px; }
.full-audio {
  align-items: center;
  background: var(--voice-inset);
  border: 1px solid #e3eaf4;
  border-radius: 8px;
  display: grid;
  gap: 6px 8px;
  grid-template-columns: minmax(0, 1fr) auto;
  padding: 6px 8px;
}
.full-audio-info { grid-column: 1 / -1; min-width: 0; overflow-wrap: anywhere; }
.full-audio strong { font-size: 12px; }
.full-audio small { display: block; }
.task-card .compact { min-height: 26px; padding: 2px 7px; }
.task-card audio { height: 28px; }
.voice-page audio { display: block; height: 38px; min-width: 0; width: 100%; }
.audio-error { grid-column: 1 / -1; }
.subtitle-actions { grid-column: 1 / -1; }
.subtitle-actions:empty { display: none; }
.subtitle-status { align-items: center; color: var(--voice-muted); display: inline-flex; font-size: 13px; gap: 6px; }
.segment-results { display: grid; gap: 12px; }
.segment-text-details summary { cursor: pointer; }
.segment-text-details[open] summary { margin-bottom: 8px; }
.segment-result { border: 1px solid var(--voice-border); border-radius: 12px; display: grid; gap: 10px; padding: 14px; }
.segment-meta { align-items: center; display: flex; font-size: 15px; gap: 6px; justify-content: space-between; }
.segment-meta small { background: var(--voice-inset); border-radius: 7px; font-variant-numeric: tabular-nums; padding: 3px 7px; }
.segment-audio { border-top: 1px solid var(--voice-border); min-width: 0; padding-top: 8px; }
.segment-audio small { display: block; margin-top: 4px; }
.voice-select-all {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-height: 34px;
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}
.voice-select-all.disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.voice-select-all input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--primary);
  cursor: pointer;
}
.voice-select-all.disabled input {
  cursor: not-allowed;
}
.spin { animation: voice-spin .8s linear infinite; }
@keyframes voice-spin { to { transform: rotate(360deg); } }
@container (max-width: 820px) {
  .task-list { grid-template-columns: minmax(0, 1fr); }
}
@container (min-width: 510px) {
  .full-audio { grid-template-columns: minmax(80px, .65fr) minmax(180px, 1.35fr) auto auto; }
  .full-audio-info, .subtitle-actions { grid-column: auto; }
  .audio-error { order: 1; }
  .task-footer time { font-size: 11px; }
}
@container (max-width: 320px) {
  .full-audio audio { grid-column: 1 / -1; }
  .full-audio > .voice-button { justify-self: start; }
}
@media (max-width: 500px) {
  .plan-fields-row,
  .execution-switch { grid-template-columns: minmax(0, 1fr); }
}
@media (prefers-reduced-motion: reduce) {
  .spin, .voice-plan-drawer[open] { animation: none; }
}
</style>
