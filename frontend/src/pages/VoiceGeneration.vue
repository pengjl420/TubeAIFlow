<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { AudioLines, CheckCircle2, ChevronLeft, ChevronRight, Clock3, Copy, Download, Loader2, Pause, Play, RefreshCw, RotateCcw, Search, Trash2, XCircle } from 'lucide-vue-next'
import { listVoices, type VoiceProfile } from '../api/voices'
import { downloadSubtitles, generateTaskSubtitles, subtitleModes, type SubtitleMode } from '../api/forcedSubtitles'
import { voiceTagText } from '../utils/tts'
import {
  deleteVoiceGenerationTask,
  listVoiceGenerationTasks,
  pauseVoiceGenerationTask,
  resumeVoiceGenerationTask,
  voiceGenerationAudioUrl,
  voiceGenerationSegmentAudioUrl,
  type VoiceGenerationTask,
} from '../api/voiceGeneration'
import { listStandardPrompts, TRANSCRIPT_PROMPT_KEY } from '../api/standardPrompts'
import { generatePlanAudio, listVideoPlans, saveVideoPlan, type VideoPlanSummary } from '../api/videoPlans'
import { confirmAction, dismissToast, showToast, type ToastOptions } from '../services/feedback'

const voices = ref<VoiceProfile[]>([])
const tasks = ref<VoiceGenerationTask[]>([])
const voiceProfileId = ref('')
const text = ref('')
const planPicker = ref<HTMLSelectElement | null>(null)
const historyHeading = ref<HTMLElement | null>(null)
const title = ref('')
const plans = ref<VideoPlanSummary[]>([])
const selectedPlanId = ref('')
const promptLoading = ref(false)
const savingPlan = ref(false)
const outputFilename = ref('')
const submitting = ref(false)
const loading = ref(false)
const voiceLoading = ref(false)
const planLoading = ref(false)
const taskError = ref('')
const voiceError = ref('')
const planError = ref('')
const taskConfirming = ref(false)
const openedSegments = ref<Record<string, boolean>>({})
const audioErrors = ref<Record<string, boolean>>({})
let playingAudio: HTMLAudioElement | null = null
const operatingTaskId = ref('')
const subtitleRun = ref<{ taskId: string; mode: SubtitleMode } | null>(null)
const taskSearch = ref('')
const statusFilter = ref('all')
const taskPage = ref(1)
const pageSize = ref(10)
const segmentPages = ref<Record<string, number>>({})
const segmentPageSize = 5
const lastUpdatedAt = ref<Date | null>(null)
let pollTimer: number | undefined
let pageRevision = 0
let mounted = false
let taskRequest: Promise<void> | null = null
let plansRevision = 0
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
  if (invalidFilename.test(outputFilename.value)) return '文件名中不能使用路径或 Windows 不支持的字符。'
  const stem = normalizedFilename.value.slice(0, -4)
  if (!stem.trim() || /[ .]$/.test(stem)) return '文件名不能为空或以空格、句点结尾。'
  if (reservedFilename.test(stem)) return '请使用 Windows 非保留文件名。'
  if (normalizedFilename.value.length > 200) return '加上 .wav 后，文件名不能超过 200 个字符。'
  return ''
})
const validation = computed(() => {
  if (!title.value.trim()) return '请填写视频标题。'
  if (!voices.value.some(voice => voice.id === voiceProfileId.value)) return '请选择参考音色。'
  if (filenameError.value) return filenameError.value
  if (!transcriptLines.value.length) return '请粘贴或输入已分段的逐字稿。'
  if (transcriptLength.value > 50000) return '请将逐字稿缩短至 50,000 字符以内。'
  return ''
})
const selectedPlan = computed(() => plans.value.find(plan => plan.id === selectedPlanId.value))
const runningCount = computed(() => tasks.value.filter(task => task.status === 'running').length)
const queuedCount = computed(() => tasks.value.filter(task => task.status === 'queued').length)
const activeCount = computed(() => runningCount.value + queuedCount.value)
const operationBusy = computed(() => !!operatingTaskId.value || taskConfirming.value)
const planTask = computed(() => tasks.value.find(task => task.id === selectedPlan.value?.task_id))
const filteredTasks = computed(() => {
  const query = taskSearch.value.trim().toLocaleLowerCase()
  const priority: Record<string, number> = { running: 0, queued: 1, paused: 2, failed: 3, completed: 4 }
  return tasks.value.filter(task => statusFilter.value === 'all' || task.status === statusFilter.value)
    .filter(task => !query || [task.id, task.video_title || '', task.output_filename, task.voice_profile_name, task.text].some(value => value.toLocaleLowerCase().includes(query)))
    .slice().sort((a, b) => (priority[a.status] ?? 9) - (priority[b.status] ?? 9) || (a.status === 'queued' && b.status === 'queued' ? a.queue_sequence - b.queue_sequence : new Date(b.created_at).getTime() - new Date(a.created_at).getTime()))
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredTasks.value.length / pageSize.value)))
const pagedTasks = computed(() => filteredTasks.value.slice((taskPage.value - 1) * pageSize.value, taskPage.value * pageSize.value))

async function exportSubtitles(task: VoiceGenerationTask, mode: SubtitleMode) {
  if (subtitleRun.value || operatingTaskId.value === task.id) return
  subtitleRun.value = { taskId: task.id, mode }
  try {
    downloadSubtitles(await generateTaskSubtitles(task.id, mode))
    notify({ title: '字幕已生成', description: 'SRT 已保存到配音目录，并开始下载。', tone: 'success' })
  } catch (cause) {
    notifyError(cause, '字幕生成失败')
  } finally {
    subtitleRun.value = null
  }
}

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
  segmentPages.value[task.id] = Math.min(Math.max(1, page), segmentTotalPages(task))
}

async function copyText(message: string, successTitle: string) {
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
      document.body.appendChild(textarea)
      textarea.select()
      copied = document.execCommand('copy')
    } catch {
      copied = false
    } finally {
      textarea.remove()
      if (focused instanceof HTMLElement) focused.focus()
    }
  }
  notify(copied
    ? { title: successTitle, tone: 'success' }
    : { title: '复制失败', description: '浏览器未允许访问剪贴板，请重试。', tone: 'danger', duration: 4000 })
}

function taskSegmentCount(task: VoiceGenerationTask) {
  return task.segment_count || splitLines(task.text).length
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
    voices.value = await listVoices()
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

async function loadPlans() {
  if (planLoading.value) return
  planLoading.value = true
  const revision = plansRevision
  try {
    const items = await listVideoPlans()
    if (revision !== plansRevision) return
    plans.value = items
    if (!selectedPlan.value) selectedPlanId.value = items.find(plan => !plan.task_id)?.id ?? items[0]?.id ?? ''
    planError.value = ''
  } catch (cause) {
    planError.value = message(cause, '视频计划加载失败')
  } finally {
    planLoading.value = false
  }
}

async function refreshTasks(manual = false) {
  if (manual) loading.value = true
  if (!taskRequest) {
    const revision = pageRevision
    taskRequest = (async () => {
      try {
        const items = await listVoiceGenerationTasks()
        if (!mounted || revision !== pageRevision) return
        tasks.value = items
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

async function refreshAfterMutation() {
  await taskRequest
  if (mounted) await refreshTasks()
}

function revealTask(id: string) {
  taskSearch.value = id
  statusFilter.value = 'all'
  taskPage.value = 1
  focusHistory()
}

function focusHistory() {
  void nextTick(() => {
    historyHeading.value?.focus({ preventScroll: true })
    historyHeading.value?.scrollIntoView({ block: 'start' })
  })
}

function clearFilters() {
  taskSearch.value = ''
  statusFilter.value = 'all'
  taskPage.value = 1
}

function audioStarted(event: Event) {
  const audio = event.currentTarget as HTMLAudioElement
  if (playingAudio !== audio) playingAudio?.pause()
  playingAudio = audio
}

function setSegmentsOpen(taskId: string, event: Event) {
  openedSegments.value[taskId] = (event.currentTarget as HTMLDetailsElement).open
}

async function copySegmentationPrompt() {
  promptLoading.value = true
  try {
    const prompt = (await listStandardPrompts()).find(item => item.key === TRANSCRIPT_PROMPT_KEY)
    if (!prompt) throw new Error('逐字稿分段提示词不存在')
    await copyText(prompt.content, '逐字稿分段提示词已复制')
  } catch (err) {
    notifyError(err, '读取分段提示词失败')
  } finally {
    promptLoading.value = false
  }
}

async function saveSegments() {
  if (validation.value || savingPlan.value || submitting.value) return
  savingPlan.value = true
  try {
    const count = transcriptLines.value.length
    const plan = await saveVideoPlan({
      title: title.value,
      voice_profile_id: voiceProfileId.value,
      original_transcript: text.value,
      output_filename: normalizedFilename.value,
    })
    plansRevision++
    plans.value = [plan, ...plans.value.filter(item => item.id !== plan.id)]
    selectedPlanId.value = plan.id
    title.value = ''
    text.value = ''
    outputFilename.value = ''
    notify({ title: `已保存 ${count} 条逐字稿分段`, tone: 'success' })
    savingPlan.value = false
    await nextTick()
    planPicker.value?.focus()
  } catch (err) {
    notifyError(err, '保存逐字稿分段失败')
  } finally {
    savingPlan.value = false
  }
}

async function submitTask() {
  const plan = selectedPlan.value
  if (!plan || plan.task_id || submitting.value || savingPlan.value) return
  submitting.value = true
  try {
    const task = await generatePlanAudio(plan.id)
    pageRevision++
    plansRevision++
    plans.value = plans.value.map(item => item.id === plan.id ? { ...item, task_id: task.id } : item)
    tasks.value = [task, ...tasks.value.filter(item => item.id !== task.id)]
    revealTask(task.id)
    void refreshAfterMutation()
    notify({
      title: `已提交 ${taskSegmentCount(task)} 个分段`,
      description: '系统将逐条生成并自动合并完整音频',
      tone: 'success',
    })
  } catch (err) {
    notifyError(err, '配音任务提交失败')
  } finally {
    submitting.value = false
  }
}

function statusText(task: VoiceGenerationTask) {
  if (task.status === 'running') return '逐段生成中'
  if (task.status === 'queued') return task.queue_position ? `排队第 ${task.queue_position} 位` : '排队中'
  if (task.status === 'paused') return '已暂停'
  return task.status === 'completed' ? '生成完成' : '生成失败'
}

function replaceTask(task: VoiceGenerationTask) {
  pageRevision++
  tasks.value = tasks.value.map(item => item.id === task.id ? task : item)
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
    notify({ title: '任务已恢复', description: '任务已重新加入生成队列。', tone: 'success' })
  } catch (err) {
    notifyError(err, '恢复任务失败')
  } finally {
    operatingTaskId.value = ''
    void refreshAfterMutation()
  }
}

async function deleteTask(task: VoiceGenerationTask) {
  if (operationBusy.value || subtitleRun.value?.taskId === task.id) return
  taskConfirming.value = true
  const confirmed = await confirmAction({
    title: '删除配音任务',
    description: `确定删除“${task.output_filename}”吗？`,
    detail: '任务记录将永久删除，已有生成文件会移入系统回收站。' + (task.plan_id ? ' 保存的视频计划可再次提交。' : ''),
    confirmText: '删除任务',
    tone: 'danger',
  })
  taskConfirming.value = false
  if (!confirmed || subtitleRun.value?.taskId === task.id) return
  operatingTaskId.value = task.id
  try {
    await deleteVoiceGenerationTask(task.id)
    pageRevision++
    plansRevision++
    tasks.value = tasks.value.filter(item => item.id !== task.id)
    delete segmentPages.value[task.id]
    delete openedSegments.value[task.id]
    if (taskSearch.value === task.id) clearFilters()
    plans.value = plans.value.map(plan => plan.task_id === task.id ? { ...plan, task_id: null } : plan)
    notify({ title: '任务已删除', description: '生成文件（如有）已移入系统回收站。', tone: 'success' })
  } catch (err) {
    notifyError(err, '删除任务失败')
  } finally {
    operatingTaskId.value = ''
    void refreshAfterMutation()
  }
}

const formatDate = (value: string | null) => value ? new Date(value).toLocaleString() : '—'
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

watch([taskSearch, statusFilter, pageSize], () => { taskPage.value = 1 })
watch(totalPages, value => { if (taskPage.value > value) taskPage.value = value })

onBeforeRouteLeave(async () => {
  if (savingPlan.value) return false
  if (!title.value.trim() && !text.value.trim() && !outputFilename.value.trim()) return true
  return confirmAction({
    title: '视频计划尚未保存',
    description: '离开后，当前填写的视频计划会丢失。',
    confirmText: '离开页面',
    tone: 'danger',
  })
})

function protectDraft(event: BeforeUnloadEvent) {
  if (savingPlan.value || title.value.trim() || text.value.trim() || outputFilename.value.trim()) {
    event.preventDefault()
    event.returnValue = true
  }
}

function refreshOnReturn() {
  if (document.hidden) return
  void refreshTasks()
  void loadPlans()
  void loadVoices()
}

onMounted(() => {
  mounted = true
  void loadVoices()
  void loadPlans()
  void refreshTasks(true)
  pollTimer = window.setInterval(() => {
    if (!document.hidden && (activeCount.value || taskError.value)) void refreshTasks()
  }, 2500)
  document.addEventListener('visibilitychange', refreshOnReturn)
  window.addEventListener('beforeunload', protectDraft)
})
onBeforeUnmount(() => {
  mounted = false
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
  document.removeEventListener('visibilitychange', refreshOnReturn)
  window.removeEventListener('beforeunload', protectDraft)
})
</script>

<template>
  <section class="voice-page">
    <header class="taf-page-heading voice-heading taf-view-heading">
      <div>
        <h1>配音生成</h1>
        <p>按行保存逐字稿，再生成完整 WAV、分段音频和字幕。</p>
      </div>
      <div class="heading-actions">
        <button v-if="plans.length" class="voice-button saved-plan-link" type="button" :disabled="savingPlan || submitting" @click="planPicker?.focus()">
          选择已保存计划 <ChevronRight :size="16" />
        </button>
        <button class="voice-button queue-link" type="button" @click="clearFilters(); focusHistory()">
          <Clock3 :size="17" /> {{ !lastUpdatedAt && loading ? '读取队列…' : `${runningCount} 生成中 · ${queuedCount} 排队中` }}
        </button>
      </div>
    </header>

    <div class="voice-workspace">
      <article class="voice-panel">
        <header class="section-heading">
          <span class="section-icon"><AudioLines :size="20" /></span>
          <div><h2>新建视频计划</h2><p>每个非空行生成一段配音，完成后按顺序合并。</p></div>
        </header>

        <form @submit.prevent="saveSegments">
          <fieldset class="plan-fields" :disabled="savingPlan">
            <label class="plan-field wide">
              <span>视频标题</span>
              <input v-model="title" required maxlength="200" placeholder="输入视频标题" />
            </label>
            <div class="plan-field">
              <div class="field-heading">
                <label for="voice-profile">参考音色</label>
                <RouterLink to="/voices">音色中心</RouterLink>
              </div>
              <select id="voice-profile" v-model="voiceProfileId" required :disabled="!voices.length">
                <option value="" disabled>{{ voiceLoading && !voices.length ? '正在加载音色…' : voices.length ? '请选择参考音色' : '暂无可用音色' }}</option>
                <option v-for="voice in voices" :key="voice.id" :value="voice.id">{{ voice.name }} · {{ voiceTagText(voice.tts_engine, voice.language) }}</option>
              </select>
              <div v-if="voiceError" class="inline-message warning" role="status">
                <span>{{ voiceError }}</span><button class="voice-button" type="button" @click="loadVoices">重试</button>
              </div>
              <small v-else-if="!voiceLoading && !voices.length">在音色中心创建音色后即可保存计划。</small>
            </div>
            <label class="plan-field">
              <span>输出文件名</span>
              <input v-model="outputFilename" maxlength="200" :placeholder="defaultFilename"
                aria-describedby="filename-hint" :aria-invalid="!!filenameError" />
              <small id="filename-hint" :class="{ invalid: filenameError }">{{ filenameError || '留空时使用视频标题。可填写视频文件名，配音会使用同名 .wav。' }}</small>
            </label>
            <div class="plan-field wide">
              <div class="field-heading transcript-heading">
                <label for="voice-transcript">逐字稿</label>
                <button class="voice-button compact" type="button" :disabled="promptLoading" @click="copySegmentationPrompt">
                  <Copy :size="14" /> {{ promptLoading ? '正在读取…' : '复制分段提示词' }}
                </button>
              </div>
              <textarea id="voice-transcript" v-model="text" required aria-describedby="transcript-hint transcript-count"
                :aria-invalid="transcriptLength > 50000" placeholder="粘贴已分段的逐字稿，每行一段。" />
              <div class="editor-footer">
                <small id="transcript-hint" :class="{ invalid: transcriptLength > 50000 }">{{ transcriptLength > 50000 ? '已超过字符上限，请缩短逐字稿。' : '保存时自动跳过空行。' }}</small>
                <small id="transcript-count" :class="{ invalid: transcriptLength > 50000 }">{{ transcriptLines.length.toLocaleString() }} 段 · {{ transcriptLength.toLocaleString() }} / 50,000 字符</small>
              </div>
            </div>
          </fieldset>
          <details v-if="transcriptLines.length" class="disclosure segment-preview">
            <summary>预览分段 <span>{{ transcriptLines.length }} 段</span></summary>
            <ol><li v-for="(line, index) in transcriptLines.slice(0, 6)" :key="index">{{ line }}</li></ol>
            <p v-if="transcriptLines.length > 6">其余 {{ transcriptLines.length - 6 }} 段将一并保存。</p>
          </details>
          <div class="plan-footer">
            <small v-if="validation" id="save-hint">{{ validation }}</small>
            <button class="voice-button primary" type="submit" :disabled="!!validation || savingPlan || submitting"
              :aria-describedby="validation ? 'save-hint' : undefined">
              <Loader2 v-if="savingPlan" class="spin" :size="16" />
              {{ savingPlan ? '正在保存…' : '保存计划' }}
            </button>
          </div>
        </form>
      </article>

      <article class="voice-panel plan-panel">
        <header class="section-heading">
          <span class="section-icon"><Play :size="20" /></span>
          <div><h2>提交配音</h2><p>从已保存的视频计划选择逐字稿。</p></div>
        </header>
        <label class="plan-field">
          <span>已保存的视频计划</span>
          <select ref="planPicker" v-model="selectedPlanId" :disabled="submitting || savingPlan || !plans.length">
            <option value="" disabled>{{ planLoading ? '正在读取视频计划…' : plans.length ? '请选择视频计划' : '暂无已保存的视频计划' }}</option>
            <option v-for="plan in plans" :key="plan.id" :value="plan.id">{{ plan.title }}{{ plan.task_id ? '（已有配音任务）' : '' }}</option>
          </select>
        </label>
        <div v-if="planError" class="inline-message warning" role="status">
          <span>{{ planError }}</span><button class="voice-button" type="button" @click="loadPlans">重试</button>
        </div>
        <div v-if="selectedPlan" class="plan-selection">
          <strong>{{ selectedPlan.title }}</strong>
          <span v-if="selectedPlan.voice_profile_name">{{ selectedPlan.voice_profile_name }} · {{ selectedPlan.output_filename }}</span>
          <span v-if="planTask">{{ statusText(planTask) }}</span>
          <span v-else-if="selectedPlan.task_id">已有配音任务 · {{ lastUpdatedAt ? '当前记录未显示该任务' : '等待加载生成记录' }}</span>
          <span v-else>提交后加入生成队列。</span>
        </div>
        <p v-else-if="!planLoading && !planError" class="plan-empty">保存计划后，可在此提交配音。</p>
        <button v-if="planTask" class="voice-button plan-submit" type="button" @click="revealTask(planTask.id)">查看配音任务 <ChevronRight :size="16" /></button>
        <button v-else class="voice-button primary plan-submit" type="button" :disabled="!selectedPlan || !!selectedPlan.task_id || submitting || savingPlan" @click="submitTask">
          <Loader2 v-if="submitting" class="spin" :size="16" /><Play v-else :size="16" />
          {{ submitting ? '正在提交…' : selectedPlan?.task_id ? '已提交配音' : '生成配音' }}
        </button>
      </article>
    </div>

    <article class="voice-panel history-panel">
      <header class="section-heading">
        <span class="section-icon"><Clock3 :size="20" /></span>
        <div>
          <h2 ref="historyHeading" tabindex="-1">生成记录</h2>
          <p>{{ activeCount ? '任务运行期间自动刷新' : '查看最近 100 条任务' }}<span v-if="lastUpdatedAt"> · {{ lastUpdatedAt.toLocaleTimeString() }} 更新</span></p>
        </div>
        <button class="voice-button refresh-history" type="button" :disabled="loading" @click="refreshTasks(true); loadPlans()">
          <RefreshCw :class="{ spin: loading }" :size="15" /> {{ loading ? '刷新中' : '刷新' }}
        </button>
      </header>
      <div v-if="taskError" class="inline-message warning" role="status">
        <span>{{ lastUpdatedAt ? '刷新失败，正在显示上次获取的记录。' : '暂时无法加载生成记录。' }} {{ taskError }}</span>
      </div>
      <div v-if="tasks.length" class="task-toolbar">
        <label class="task-search"><Search :size="16" /><input v-model="taskSearch" type="search" aria-label="搜索配音任务" placeholder="搜索标题、文件、音色、逐字稿或任务 ID" /></label>
        <select v-model="statusFilter" aria-label="配音任务状态筛选">
          <option value="all">全部状态</option><option value="running">正在生成</option><option value="queued">排队中</option><option value="paused">已暂停</option><option value="failed">失败</option><option value="completed">已完成</option>
        </select>
        <button v-if="taskSearch || statusFilter !== 'all'" class="voice-button" type="button" @click="clearFilters">清除筛选</button>
      </div>
      <div v-if="!tasks.length && !taskError" class="empty" role="status">{{ loading ? '正在加载生成记录…' : '提交配音后，可在这里查看进度和下载结果。' }}</div>
      <div v-else-if="tasks.length && !pagedTasks.length" class="empty" role="status">没有符合筛选条件的配音任务。</div>
      <div v-else class="task-list">
        <article v-for="task in pagedTasks" :key="task.id" class="task-card">
          <header class="task-heading">
            <div class="task-title">
              <h3>{{ task.video_title || task.output_filename }}</h3>
              <p>{{ task.voice_profile_name }} · {{ voiceTagText(task.tts_engine, task.language) }} · {{ taskSegmentCount(task) }} 段</p>
            </div>
            <span class="task-status" :class="task.status">
              <Loader2 v-if="task.status === 'running'" class="spin" :size="15" /><Clock3 v-else-if="task.status === 'queued'" :size="15" /><Pause v-else-if="task.status === 'paused'" :size="15" /><CheckCircle2 v-else-if="task.status === 'completed'" :size="15" /><XCircle v-else :size="15" />
              {{ statusText(task) }}
            </span>
          </header>

          <details v-if="task.error_message" class="disclosure task-error">
            <summary>{{ task.status === 'failed' ? '查看失败原因' : '查看任务提示' }}</summary>
            <p>{{ task.error_message }}</p>
            <button class="voice-button compact" type="button" @click="copyText(`任务 ID: ${task.id}\n${task.error_message}`, '错误内容已复制')"><Copy :size="14" /> 复制诊断信息</button>
          </details>

          <div v-if="task.status === 'completed' && task.audio_url" class="audio-results">
            <div class="full-audio">
              <div>
                <strong>完整音频 · {{ formatDuration(task.duration) }}</strong>
                <small>{{ task.output_filename }}</small>
              </div>
              <audio controls preload="none" :aria-label="`试听 ${task.output_filename}`" :src="voiceGenerationAudioUrl(task)"
                @play="audioStarted" @error="audioErrors[task.id] = true" @loadedmetadata="delete audioErrors[task.id]" />
              <a class="voice-button" :href="voiceGenerationAudioUrl(task, true)"><Download :size="15" /> 下载 WAV</a>
              <small v-if="audioErrors[task.id]" class="invalid audio-error">无法播放完整音频，请检查文件是否仍在配音目录。</small>
            </div>
            <details class="disclosure subtitle-options">
              <summary>生成并下载字幕（SRT） <span v-if="subtitleRun?.taskId === task.id">正在对齐…</span></summary>
              <p v-if="subtitleRun && subtitleRun.taskId !== task.id" role="status">另一条任务正在对齐字幕。</p>
              <div class="subtitle-grid">
                <div v-for="mode in subtitleModes" :key="mode.id">
                  <button class="voice-button" type="button" :disabled="!!subtitleRun || operatingTaskId === task.id" @click="exportSubtitles(task, mode.id)">
                    <Loader2 v-if="subtitleRun?.taskId === task.id && subtitleRun.mode === mode.id" class="spin" :size="15" />
                    <Download v-else :size="15" />
                    {{ subtitleRun?.taskId === task.id && subtitleRun.mode === mode.id ? '正在对齐…' : mode.label }}
                  </button>
                  <small>{{ mode.description }}</small>
                </div>
              </div>
            </details>
            <details v-if="taskSegments(task).length" class="disclosure segment-results" @toggle="setSegmentsOpen(task.id, $event)">
              <summary>分段音频 <span>{{ taskSegments(task).length }} 段</span></summary>
              <template v-if="openedSegments[task.id]">
                <div v-for="segment in pagedTaskSegments(task)" :key="segment.index" class="segment-result">
                  <p><strong>第 {{ segment.index }} 段</strong> <span>{{ formatDuration(segment.duration) }}</span></p>
                  <p>{{ segment.text }}</p>
                  <div v-if="segment.audio_url" class="segment-audio">
                    <audio controls preload="none" :aria-label="`试听第 ${segment.index} 段`" :src="voiceGenerationSegmentAudioUrl(segment)"
                      @play="audioStarted" @error="audioErrors[task.id + '/' + segment.index] = true" @loadedmetadata="delete audioErrors[task.id + '/' + segment.index]" />
                    <a class="voice-button compact" :href="voiceGenerationSegmentAudioUrl(segment, true)" :title="segment.filename"><Download :size="14" /> 下载本段</a>
                    <small v-if="audioErrors[task.id + '/' + segment.index]" class="invalid audio-error">无法播放此分段，请检查文件是否存在。</small>
                  </div>
                  <small v-else>暂无可下载的分段文件</small>
                </div>
                <footer v-if="segmentTotalPages(task) > 1" class="pager">
                  <button class="voice-button square" type="button" :disabled="segmentPage(task) <= 1" aria-label="上一页分段音频" @click="setSegmentPage(task, segmentPage(task) - 1)"><ChevronLeft :size="16" /></button>
                  <strong>{{ segmentPage(task) }} / {{ segmentTotalPages(task) }}</strong>
                  <button class="voice-button square" type="button" :disabled="segmentPage(task) >= segmentTotalPages(task)" aria-label="下一页分段音频" @click="setSegmentPage(task, segmentPage(task) + 1)"><ChevronRight :size="16" /></button>
                </footer>
              </template>
            </details>
          </div>

          <details class="disclosure task-detail">
            <summary>任务详情与逐字稿</summary>
            <p>任务 ID <code>{{ task.id }}</code></p>
            <p class="source-text">{{ task.text }}</p>
            <div class="task-actions">
              <button class="voice-button compact" type="button" @click="copyText(task.id, '任务 ID 已复制')"><Copy :size="14" /> 复制任务 ID</button>
              <button class="voice-button compact" type="button" @click="copyText(task.text, '逐字稿已复制')"><Copy :size="14" /> 复制逐字稿</button>
            </div>
          </details>

          <footer class="task-footer">
            <time :datetime="task.created_at">创建于 {{ formatDate(task.created_at) }}</time>
            <div class="task-actions">
              <button v-if="task.status === 'queued' || task.status === 'running'" class="voice-button compact" type="button" :disabled="operationBusy" @click="pauseTask(task)"><Pause :size="14" /> {{ operatingTaskId === task.id ? '正在处理…' : '暂停' }}</button>
              <button v-if="task.status === 'paused'" class="voice-button compact" type="button" :disabled="operationBusy" @click="resumeTask(task)"><RotateCcw :size="14" /> {{ operatingTaskId === task.id ? '正在处理…' : '恢复' }}</button>
              <button v-if="task.status !== 'running'" class="voice-button compact danger" type="button" :disabled="operationBusy || subtitleRun?.taskId === task.id" @click="deleteTask(task)"><Trash2 :size="14" /> 删除</button>
            </div>
          </footer>
        </article>
      </div>
      <footer v-if="filteredTasks.length" class="history-footer">
        <span>{{ filteredTasks.length }} 个匹配任务</span>
        <label>每页 <select v-model="pageSize" aria-label="每页配音任务数"><option :value="10">10</option><option :value="20">20</option><option :value="50">50</option></select></label>
        <div class="pager">
          <button class="voice-button square" type="button" :disabled="taskPage <= 1" aria-label="上一页任务" @click="taskPage--"><ChevronLeft :size="16" /></button>
          <strong>{{ taskPage }} / {{ totalPages }}</strong>
          <button class="voice-button square" type="button" :disabled="taskPage >= totalPages" aria-label="下一页任务" @click="taskPage++"><ChevronRight :size="16" /></button>
        </div>
      </footer>
    </article>
  </section>
</template>
<style scoped>
.voice-page {
  --voice-text: #192537;
  --voice-muted: #53647b;
  --voice-border: #dce5ef;
  --voice-accent: #145bd7;
  color: var(--voice-text);
  container-type: inline-size;
  margin-inline: auto;
  max-width: 1360px;
  min-width: 0;
}
.voice-heading { flex-wrap: wrap; gap: 12px; }
.voice-heading > div p { white-space: normal; }
.heading-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.saved-plan-link.voice-button { display: none; }
.queue-link.voice-button { background: #eaf2ff; border-color: #cfddf5; color: #164eae; }
.voice-workspace { display: grid; gap: 16px; grid-template-columns: minmax(0, 1.7fr) minmax(0, 1fr); align-items: start; }
.voice-panel {
  background: #fff;
  border: 1px solid var(--voice-border);
  border-radius: 14px;
  padding: clamp(14px, 2.2cqi, 24px);
  min-width: 0;
}
.section-heading { align-items: center; display: flex; gap: 12px; margin-bottom: 18px; }
.section-heading h2 { font-size: 17px; margin: 0; scroll-margin-top: 90px; }
.section-heading p { color: var(--voice-muted); font-size: 13px; margin: 4px 0 0; }
.section-icon {
  align-items: center;
  background: #eaf2ff;
  border-radius: 10px;
  color: var(--voice-accent);
  display: inline-flex;
  flex: 0 0 40px;
  height: 40px;
  justify-content: center;
}
.plan-fields { border: 0; display: grid; gap: 16px; grid-template-columns: repeat(2, minmax(0, 1fr)); margin: 0; min-width: 0; padding: 0; }
.plan-field { align-content: start; display: grid; gap: 7px; min-width: 0; }
.plan-field.wide { grid-column: 1 / -1; }
.plan-field > span, .field-heading label { font-size: 13px; font-weight: 700; }
.field-heading, .editor-footer { align-items: center; display: flex; flex-wrap: wrap; gap: 6px 12px; justify-content: space-between; }
.field-heading a { color: var(--voice-accent); font-size: 12px; }
.voice-page :is(input, select, textarea) {
  background: #fff;
  border: 1px solid #cfdbe9;
  border-radius: 8px;
  color: var(--voice-text);
  font: inherit;
  font-size: 14px;
  min-height: 40px;
  min-width: 0;
  padding: 8px 10px;
}
.plan-field :is(input, select, textarea) { width: 100%; }
.voice-page input::placeholder, .voice-page textarea::placeholder { color: #65778f; }
.voice-page textarea { line-height: 1.65; min-height: 192px; resize: vertical; }
.voice-page :is(button, a, input, select, textarea, summary, audio, h2):focus-visible { outline: 2px solid var(--voice-accent); outline-offset: 3px; }
.voice-page [aria-invalid="true"] { border-color: #b72c42; }
.voice-page small { color: var(--voice-muted); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.voice-page .invalid { color: #a61f38; }
.editor-footer small:last-child { font-variant-numeric: tabular-nums; }
.voice-button {
  align-items: center;
  background: #fff;
  border: 1px solid #ced9e7;
  border-radius: 8px;
  color: #2c4260;
  cursor: pointer;
  display: inline-flex;
  flex-shrink: 0;
  font: inherit;
  font-size: 13px;
  font-weight: 650;
  gap: 7px;
  justify-content: center;
  min-height: 38px;
  padding: 7px 12px;
  text-decoration: none;
}
.voice-button:hover:not(:disabled) { background: #eef5ff; border-color: #aac3ea; color: #164eae; }
.voice-button:disabled, .voice-page select:disabled { cursor: not-allowed; opacity: .6; }
.voice-button.primary { background: var(--voice-accent); border-color: var(--voice-accent); color: #fff; min-height: 42px; }
.voice-button.primary:hover:not(:disabled) { background: #104cb7; color: #fff; }
.voice-button.compact { min-height: 32px; padding: 5px 9px; }
.voice-button.square { min-width: 36px; padding: 5px; }
.voice-button.danger { color: #a61f38; }
.voice-button.danger:hover:not(:disabled) { background: #fff1f2; border-color: #e8aab5; color: #93162e; }
.plan-footer { align-items: center; display: flex; flex-wrap: wrap; gap: 12px; justify-content: flex-end; margin-top: 16px; }
.plan-footer small { margin-right: auto; }
.plan-footer .voice-button { min-width: 110px; }
.plan-selection, .plan-empty {
  background: #f4f7fb;
  border: 1px solid #e6edf5;
  border-radius: 9px;
  color: var(--voice-muted);
  display: grid;
  font-size: 13px;
  gap: 6px;
  margin: 14px 0 0;
  overflow-wrap: anywhere;
  padding: 12px;
}
.plan-selection strong { color: var(--voice-text); font-size: 14px; }
.plan-panel select { scroll-margin-top: 90px; }
.plan-submit { margin-top: 14px; width: 100%; }
.inline-message { align-items: center; border: 1px solid #f0d4a8; border-radius: 8px; display: flex; font-size: 13px; gap: 8px; justify-content: space-between; margin-block: 8px; overflow-wrap: anywhere; padding: 9px 12px; }
.warning { background: #fff8ed; color: #79501c; }

.history-panel { margin-top: 16px; }
.refresh-history { margin-left: auto; }
.task-toolbar, .history-footer, .task-footer {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: space-between;
}
.task-toolbar { justify-content: flex-start; margin-bottom: 14px; }
.task-search {
  align-items: center;
  border: 1px solid #cfdbe9;
  border-radius: 8px;
  color: var(--voice-muted);
  display: flex;
  flex: 1 1 210px;
  gap: 8px;
  max-width: 430px;
  min-width: 0;
  padding-left: 10px;
}
.task-search svg { flex-shrink: 0; }
.task-search input { border: 0; min-height: 38px; width: 100%; }
.empty { background: #f5f8fc; border-radius: 10px; color: var(--voice-muted); font-size: 14px; padding: 30px 14px; text-align: center; }
.task-list { display: grid; gap: 12px; }
.task-card { border: 1px solid var(--voice-border); border-radius: 11px; display: grid; gap: 10px; min-width: 0; padding: 14px; }
.task-heading { align-items: flex-start; display: flex; flex-wrap: wrap; gap: 8px 14px; justify-content: space-between; }
.task-title { flex: 1 1 160px; min-width: 0; overflow-wrap: anywhere; }
.task-title h3 { font-size: 15px; margin: 0; }
.task-title p { color: var(--voice-muted); font-size: 12px; margin: 4px 0 0; }
.task-status { align-items: center; background: #eef2fa; border-radius: 999px; color: #465775; display: inline-flex; flex-shrink: 0; font-size: 12px; font-weight: 700; gap: 6px; padding: 5px 9px; }
.task-status.running { background: #eaf2ff; color: #164eae; }
.task-status.completed { background: #e5f6ed; color: #146344; }
.task-status.paused { background: #fff4da; color: #805500; }
.task-status.failed { background: #ffedf0; color: #a61f38; }
.task-footer { border-top: 1px solid #e8eef5; color: var(--voice-muted); font-size: 12px; padding-top: 8px; }
.task-actions, .pager { align-items: center; display: flex; flex-wrap: wrap; gap: 7px; }
.pager { justify-content: flex-end; }
.pager strong { color: var(--voice-muted); font-size: 12px; min-width: 44px; text-align: center; }
.history-footer { color: var(--voice-muted); font-size: 13px; justify-content: flex-end; margin-top: 14px; }
.history-footer > span { margin-right: auto; }
.history-footer select { margin-left: 4px; min-height: 36px; }

.disclosure { border-top: 1px solid #e8eef5; min-width: 0; padding-top: 4px; }
.disclosure summary { color: #2c4260; cursor: pointer; font-size: 13px; font-weight: 650; min-height: 34px; padding: 8px 2px; }
.disclosure summary span { color: var(--voice-muted); font-size: 12px; font-weight: 500; margin-left: 7px; }
.disclosure p, .disclosure ol { color: var(--voice-muted); font-size: 13px; margin: 6px 0 10px; overflow-wrap: anywhere; }
.segment-preview { margin-top: 10px; }
.segment-preview ol { max-height: 220px; overflow: auto; padding-left: 26px; }
.segment-preview li { padding-block: 3px; }
.task-error { background: #fff4f5; border: 1px solid #f2cbd2; border-radius: 8px; padding: 0 10px 4px; }
.task-error summary { color: #a61f38; }
.task-error p, .task-detail .source-text { max-height: 220px; overflow: auto; white-space: pre-wrap; }
.task-detail code { user-select: all; }
.audio-results { display: grid; gap: 6px; min-width: 0; }
.full-audio {
  align-items: center;
  background: #f3f7fc;
  border-radius: 9px;
  display: grid;
  gap: 10px;
  grid-template-columns: minmax(0, .8fr) minmax(190px, 1.2fr) auto;
  padding: 10px;
}
.full-audio strong { font-size: 13px; }
.full-audio small { display: block; }
.voice-page audio { display: block; height: 38px; min-width: 0; width: 100%; }
.audio-error { grid-column: 1 / -1; }
.subtitle-grid { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit, minmax(min(100%, 225px), 1fr)); padding: 4px 0 8px; }
.subtitle-grid > div { align-items: start; display: grid; gap: 5px; justify-items: start; }
.segment-result { border-bottom: 1px solid #e8eef5; padding: 4px 0 10px; }
.segment-result p strong { color: var(--voice-text); }
.segment-result p span { font-variant-numeric: tabular-nums; margin-left: 6px; }
.segment-audio { align-items: center; display: grid; gap: 8px; grid-template-columns: minmax(0, 340px) auto; justify-content: start; }
.segment-results .pager { margin-top: 8px; }
.spin { animation: voice-spin .8s linear infinite; }
@keyframes voice-spin { to { transform: rotate(360deg); } }
@container (max-width: 740px) {
  .voice-workspace { grid-template-columns: minmax(0, 1fr); }
  .saved-plan-link.voice-button { display: inline-flex; }
}
@container (max-width: 490px) {
  .plan-fields, .full-audio, .segment-audio { grid-template-columns: minmax(0, 1fr); }
  .segment-audio { justify-content: stretch; }
  .section-heading { flex-wrap: wrap; }
  .section-heading > div { flex: 1 1 120px; }
}
@media (prefers-reduced-motion: reduce) {
  .spin { animation: none; }
}
</style>
