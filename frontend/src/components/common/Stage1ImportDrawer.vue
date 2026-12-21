<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  AlertCircle,
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  CheckCircle2,
  Clock,
  FileJson,
  LoaderCircle,
  Play,
  RefreshCw,
  RotateCcw,
  Settings,
  Sparkles,
  Square,
  Trash2,
  Upload,
  X,
} from 'lucide-vue-next'
import {
  cancelStoryboardTask,
  createStoryboardTask,
  deleteStoryboardTask,
  getStoryboardConfig,
  getStoryboardTask,
  importStoryboardTaskBook,
  previewStage1File,
  retryStoryboardTask,
  runStoryboardTaskNow,
  storyboardTaskOutputUrl,
  type DeepSeekExecutionMode,
  type StoryboardConfig,
  type StoryboardPreviewResult,
  type StoryboardRoutingMode,
  type StoryboardTask,
} from '../../api/storyboardTasks'
import {
  getBookProduction,
  listShotBookVoiceTasks,
  type ShotBook,
  type ShotBookVoiceTask,
} from '../../api/shotBooks'
import { confirmAction, showToast } from '../../services/feedback'

const props = defineProps<{
  taskId?: string
  initialVoiceTaskId?: string
}>()

const emit = defineEmits<{
  close: []
  imported: [book: ShotBook]
  openBook: [bookId: string]
  taskUpdated: [task: StoryboardTask]
  taskDeleted: [taskId: string]
}>()

const router = useRouter()
const dialog = ref<HTMLDialogElement>()
const fileInput = ref<HTMLInputElement>()
const srtInput = ref<HTMLInputElement>()

const loading = ref(true)
const error = ref('')
const config = ref<StoryboardConfig | null>(null)

// Create-mode state
const dragging = ref(false)
const file = ref<File | null>(null)
const srtFile = ref<File | null>(null)
const preview = ref<StoryboardPreviewResult | null>(null)
const previewing = ref(false)
const voiceTasks = ref<ShotBookVoiceTask[]>([])
const loadingVoices = ref(false)
const voiceError = ref('')
const voiceTaskId = ref(props.initialVoiceTaskId || '')
const projectTitle = ref('')
const projectTitleCustomized = ref(false)
const autoImport = ref(true)
const executionMode = ref<DeepSeekExecutionMode>('off_peak')
const routingMode = ref<StoryboardRoutingMode>('hybrid')
const batchSize = ref(15)
const concurrency = ref(1)
const maxBatchesText = ref('')

// Task-detail mode state
const activeTask = ref<StoryboardTask | null>(null)
const busyAction = ref<'submit' | 'cancel' | 'retry' | 'run_now' | 'import' | 'delete' | null>(null)

let pollTimer: number | null = null
let pollErrorCount = 0
let backdropPointerDown = false
let notifiedAutoImport = false

const selectedVoice = computed(() => voiceTasks.value.find(item => item.id === voiceTaskId.value))
const productionHint = computed(() => {
  if (!selectedVoice.value) return ''
  const production = selectedVoice.value.production
  if (!production) return '已关联配音：将自动复用口播字幕（若已生成）和项目标题。'
  if (production.published) return `「${production.title}」已发布，仍保留原有制作记录。`
  if (production.book_id) return `「${production.title}」已有分镜文档。可在「制作管理」中更换关联。`
  return `生成期间自动同步至「${production.title}」，QA 无异常时自动导入并更新制作进度。`
})

const isTaskActive = computed(() =>
  activeTask.value?.status === 'queued' || activeTask.value?.status === 'running',
)
const taskProgressPercent = computed(() => {
  const total = activeTask.value?.total_batches || 0
  if (!total) return 0
  return Math.min(100, Math.round(((activeTask.value?.completed_batches || 0) / total) * 100))
})
const canSubmit = computed(() =>
  Boolean(
    config.value?.deepseek_configured
    && config.value?.template_exists
    && file.value
    && preview.value
    && !previewing.value
    && !busyAction.value,
  ),
)
const willWaitForOffPeak = computed(() =>
  executionMode.value === 'off_peak' && Boolean(config.value && !config.value.deepseek_window.is_off_peak),
)
const qaErrors = computed(() =>
  (activeTask.value?.result?.issues ?? []).filter(item => item.severity === 'error'),
)
const qaWarnings = computed(() =>
  (activeTask.value?.result?.issues ?? []).filter(item => item.severity !== 'error'),
)

onMounted(() => {
  dialog.value?.showModal()
  void init()
})

onBeforeUnmount(() => {
  stopPolling()
})

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

function startPolling(id: string) {
  stopPolling()
  pollErrorCount = 0
  pollTimer = window.setInterval(() => {
    void pollTask(id)
  }, 1500)
}

async function init() {
  loading.value = true
  error.value = ''
  try {
    config.value = await getStoryboardConfig()
    if (props.taskId) {
      await loadTask(props.taskId)
    } else {
      void loadVoiceTasks()
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '加载 AI 分镜配置失败'
  } finally {
    loading.value = false
  }
}

async function loadVoiceTasks() {
  loadingVoices.value = true
  voiceError.value = ''
  try {
    voiceTasks.value = await listShotBookVoiceTasks()
    if (voiceTaskId.value && !projectTitleCustomized.value) {
      const matched = voiceTasks.value.find(item => item.id === voiceTaskId.value)
      if (matched) projectTitle.value = matched.title
    }
  } catch (err) {
    voiceError.value = err instanceof Error ? err.message : '加载配音任务失败'
  } finally {
    loadingVoices.value = false
  }
}

async function loadTask(id: string) {
  error.value = ''
  try {
    const task = await getStoryboardTask(id)
    activeTask.value = task
    emit('taskUpdated', task)
    if (task.status === 'queued' || task.status === 'running') {
      startPolling(task.id)
    } else {
      stopPolling()
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '读取 AI 分镜任务失败'
  }
}

async function pollTask(id: string) {
  if (!activeTask.value || activeTask.value.id !== id) {
    stopPolling()
    return
  }
  try {
    const previousStatus = activeTask.value.status
    const task = await getStoryboardTask(id)
    pollErrorCount = 0
    if (error.value && task.status !== 'failed') error.value = ''
    activeTask.value = task
    emit('taskUpdated', task)
    if (task.status !== 'queued' && task.status !== 'running') {
      stopPolling()
      if (task.status === 'succeeded' && task.book_id && !notifiedAutoImport && previousStatus !== 'succeeded') {
        notifiedAutoImport = true
        showToast({
          title: 'AI 分镜已自动导入分镜管理',
          description: `「${task.project_title}」已完成生成与入库，可直接进入参考图与批量生图。`,
          tone: 'success',
        })
      } else if (task.status === 'needs_review' && previousStatus !== 'needs_review') {
        showToast({
          title: task.error_count > 0 ? `生成完成，发现 ${task.error_count} 个 QA 异常` : '分镜工作簿已生成',
          description: task.error_count > 0
            ? '请查看异常明细，可重试修复或确认强制导入。'
            : '请确认后导入分镜管理。',
          tone: task.error_count > 0 ? 'warning' : 'success',
        })
      } else if (task.status === 'failed' && task.error) {
        error.value = task.error
      }
    }
  } catch (err) {
    pollErrorCount += 1
    if (pollErrorCount >= 3) {
      stopPolling()
      error.value = err instanceof Error ? err.message : '读取任务进度失败'
    }
  }
}

watch([batchSize, routingMode], () => {
  if (file.value && !activeTask.value) {
    void runPreview(file.value)
  }
})

function close() {
  if (busyAction.value === 'import' || busyAction.value === 'submit') return
  stopPolling()
  dialog.value?.close()
}

function trackBackdrop(event: PointerEvent) {
  const bounds = dialog.value?.getBoundingClientRect()
  backdropPointerDown = event.target === dialog.value && !!bounds && event.clientX < bounds.left
}

function openFilePicker() {
  if (previewing.value || busyAction.value) return
  fileInput.value?.click()
}

function openSrtPicker() {
  if (busyAction.value) return
  srtInput.value?.click()
}

function handleDragLeave(event: DragEvent) {
  const current = event.currentTarget
  const related = event.relatedTarget
  if (current instanceof HTMLElement && related instanceof Node && current.contains(related)) return
  dragging.value = false
}

async function selectStage1File(next?: File) {
  if (!next || previewing.value) return
  if (!next.name.toLowerCase().endsWith('.json')) {
    error.value = '请选择 .json 格式的 stage1_master.json 文件。'
    return
  }
  file.value = next
  preview.value = null
  error.value = ''
  await runPreview(next)
}

async function runPreview(targetFile: File) {
  previewing.value = true
  error.value = ''
  try {
    const result = await previewStage1File(targetFile, batchSize.value, routingMode.value)
    if (file.value !== targetFile) return
    preview.value = result
    if (!projectTitleCustomized.value) {
      projectTitle.value = selectedVoice.value?.title || result.project_metadata.project_title || ''
    }
  } catch (err) {
    preview.value = null
    error.value = err instanceof Error ? err.message : '校验 stage1_master.json 失败'
  } finally {
    previewing.value = false
  }
}

function onFileInputChange(event: Event) {
  const input = event.target as HTMLInputElement
  void selectStage1File(input.files?.[0])
  input.value = ''
}

function onDropFile(event: DragEvent) {
  dragging.value = false
  void selectStage1File(event.dataTransfer?.files[0])
}

function onSrtInputChange(event: Event) {
  const input = event.target as HTMLInputElement
  const next = input.files?.[0]
  input.value = ''
  if (!next) return
  if (!next.name.toLowerCase().endsWith('.srt')) {
    error.value = '请选择 .srt 格式的字幕文件。'
    return
  }
  srtFile.value = next
  error.value = ''
}

function applyVoiceTitle() {
  if (!projectTitleCustomized.value) {
    projectTitle.value = selectedVoice.value?.title || preview.value?.project_metadata.project_title || ''
  }
  error.value = ''
}

function goToDeepSeekSettings() {
  close()
  void router.push('/settings/general')
}

async function submitTask() {
  if (!canSubmit.value || !file.value) return
  const maxBatchesTrimmed = String(maxBatchesText.value ?? '').trim()
  let maxBatches: number | null = null
  if (maxBatchesTrimmed) {
    const parsed = Number(maxBatchesTrimmed)
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 200) {
      error.value = '「试跑批次数」必须为 1–200 的整数，或留空表示全量生成。'
      return
    }
    maxBatches = parsed
  }

  busyAction.value = 'submit'
  error.value = ''
  notifiedAutoImport = false
  try {
    const created = await createStoryboardTask({
      file: file.value,
      srtFile: srtFile.value,
      voiceTaskId: voiceTaskId.value || null,
      projectTitle: projectTitle.value.trim() || null,
      autoImport: autoImport.value,
      routingMode: routingMode.value,
      batchSize: batchSize.value,
      concurrency: concurrency.value,
      maxRepairRounds: 2,
      resume: true,
      maxBatches,
      executionMode: executionMode.value,
    })
    activeTask.value = created
    emit('taskUpdated', created)
    startPolling(created.id)
    showToast({
      title: created.waiting_for_off_peak ? '已加入 DeepSeek 空闲时段队列' : '已提交 AI 分镜任务',
      description: created.waiting_for_off_peak
        ? `当前为高峰时段，任务将在北京时间 ${formatClock(created.next_off_peak_at) || '空闲时段'} 自动开始（半价）。`
        : '后台正在运行，你可以关闭窗口继续其他工作。',
      tone: 'success',
    })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '提交 AI 分镜任务失败'
  } finally {
    busyAction.value = null
  }
}

async function cancelActiveTask() {
  if (!activeTask.value || !isTaskActive.value || activeTask.value.cancelling || busyAction.value) return
  busyAction.value = 'cancel'
  error.value = ''
  try {
    const updated = await cancelStoryboardTask(activeTask.value.id)
    activeTask.value = updated
    emit('taskUpdated', updated)
    if (updated.status === 'cancelled') stopPolling()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '取消任务失败'
  } finally {
    busyAction.value = null
  }
}

async function runActiveTaskNow() {
  if (!activeTask.value || activeTask.value.status !== 'queued' || busyAction.value) return
  const confirmed = await confirmAction({
    title: '切换为立即执行？',
    description: '当前为 DeepSeek 高峰时段，立即执行将按高峰原价计费（空闲时段为半价）。确定立即开始生成吗？',
    confirmText: '立即执行',
    tone: 'warning',
  })
  if (!confirmed) return
  busyAction.value = 'run_now'
  error.value = ''
  try {
    const updated = await runStoryboardTaskNow(activeTask.value.id)
    activeTask.value = updated
    emit('taskUpdated', updated)
    startPolling(updated.id)
    showToast({
      title: '已切换为立即执行',
      description: '后台正在唤醒并开始生成分镜。',
      tone: 'success',
    })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '切换立即执行失败'
  } finally {
    busyAction.value = null
  }
}

async function retryActiveTask(resume: boolean) {
  if (!activeTask.value || isTaskActive.value || busyAction.value) return
  if (!resume) {
    const confirmed = await confirmAction({
      title: '清理断点并重新生成？',
      description: '将清除已完成批次的缓存，从第 1 批重新调用 DeepSeek 生成（可能产生额外费用）。',
      confirmText: '确认重跑',
      tone: 'warning',
    })
    if (!confirmed) return
  }
  busyAction.value = 'retry'
  error.value = ''
  notifiedAutoImport = false
  try {
    const updated = await retryStoryboardTask(activeTask.value.id, { resume })
    activeTask.value = updated
    emit('taskUpdated', updated)
    startPolling(updated.id)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '重试任务失败'
  } finally {
    busyAction.value = null
  }
}

async function importActiveTaskBook() {
  if (!activeTask.value || !activeTask.value.output_xlsx_exists || isTaskActive.value || busyAction.value) return
  const qaErrorCount = activeTask.value.error_count
  let forceImport = false
  if (qaErrorCount > 0) {
    const confirmed = await confirmAction({
      title: `当前分镜仍有 ${qaErrorCount} 个 QA 异常`,
      description: '强制导入后，你可以直接在「分镜管理」的镜头工作台和「审核提醒」中手动修正。确定强制导入吗？',
      confirmText: '强制导入',
      tone: 'warning',
    })
    if (!confirmed) return
    forceImport = true
  }
  busyAction.value = 'import'
  error.value = ''
  try {
    const { task, book } = await importStoryboardTaskBook(activeTask.value.id, {
      force: forceImport,
    })
    activeTask.value = task
    emit('taskUpdated', task)
    if (task.voice_task_id) {
      void getBookProduction(book.id).then(production => {
        if (production) {
          showToast({
            title: '分镜已导入并同步制作管理',
            description: `「${production.title}」的分镜状态已更新为已导入。`,
            tone: 'success',
          })
        }
      }).catch(() => {})
    } else {
      showToast({
        title: '已导入分镜管理',
        description: `「${book.project_title}」已就绪，可直接进入画图与生视频流程。`,
        tone: 'success',
      })
    }
    emit('imported', book)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '导入分镜管理失败'
  } finally {
    busyAction.value = null
  }
}

async function removeActiveTask() {
  if (!activeTask.value || isTaskActive.value || busyAction.value) return
  const confirmed = await confirmAction({
    title: `删除任务「${activeTask.value.project_title || activeTask.value.source_filename}」？`,
    description: '将删除该任务的生成记录和临时产物；已导入到「分镜管理」的分镜文档不会被删除。',
    confirmText: '确认删除',
    tone: 'danger',
  })
  if (!confirmed) return
  busyAction.value = 'delete'
  error.value = ''
  try {
    const id = activeTask.value.id
    await deleteStoryboardTask(id)
    emit('taskDeleted', id)
    showToast({ title: '已删除 AI 分镜任务记录', tone: 'success' })
    dialog.value?.close()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '删除任务失败'
  } finally {
    busyAction.value = null
  }
}

function openGeneratedBook() {
  const bookId = activeTask.value?.book_id
  if (!bookId) return
  stopPolling()
  emit('openBook', bookId)
}

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1).replace(/\.0$/, '')} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`
}

function formatClock(iso?: string | null) {
  if (!iso) return ''
  const match = iso.match(/T(\d{2}:\d{2})/)
  return match ? match[1] : iso
}

function executionModeLabel(mode: DeepSeekExecutionMode) {
  return mode === 'off_peak' ? '空闲时段（半价）' : '立即执行'
}

function statusText(task: StoryboardTask) {
  if (task.status === 'queued') return task.waiting_for_off_peak ? '等待空闲时段' : '排队中'
  if (task.status === 'running') return task.cancelling ? '正在取消' : '生成中'
  if (task.status === 'needs_review') return task.error_count > 0 ? 'QA 异常待确认' : '待确认导入'
  if (task.status === 'succeeded') return task.book_id ? '已导入分镜' : '已完成'
  if (task.status === 'cancelled') return '已取消'
  return '生成失败'
}
</script>

<template>
  <dialog
    ref="dialog"
    class="stage1-drawer taf-drawer"
    aria-labelledby="stage1-drawer-title"
    @cancel.prevent="close"
    @close="emit('close')"
    @pointerdown="trackBackdrop"
    @click.self="backdropPointerDown && close()"
  >
    <header class="stage1-header">
      <div>
        <h2 id="stage1-drawer-title">
          <Sparkles :size="18" aria-hidden="true" />
          {{ activeTask ? (activeTask.project_title || activeTask.source_filename) : 'AI 分镜生成' }}
        </h2>
        <p v-if="!activeTask">上传 stage1_master.json，通过 DeepSeek 自动设计分镜提示词并接入生产流程。</p>
        <p v-else>
          {{ activeTask.source_filename }} · {{ activeTask.shots_count }} 镜 · {{ activeTask.assets_count }} 资产
          <template v-if="activeTask.voice_title"> · 关联配音：{{ activeTask.voice_title }}</template>
        </p>
      </div>
      <button
        type="button"
        class="stage1-close"
        aria-label="关闭窗口"
        :disabled="busyAction === 'import' || busyAction === 'submit'"
        @click="close"
      >
        <X :size="18" aria-hidden="true" />
      </button>
    </header>

    <div class="stage1-body">
      <div v-if="loading" class="stage1-state" role="status">
        <LoaderCircle class="spin" :size="18" aria-hidden="true" /> 正在加载 AI 分镜配置…
      </div>

      <template v-else>
        <section v-if="config && !activeTask" class="stage1-config-bar" :class="{ warn: !config.deepseek_configured }">
          <div>
            <strong>
              <CheckCircle2 v-if="config.deepseek_configured" :size="15" aria-hidden="true" />
              <AlertCircle v-else :size="15" aria-hidden="true" />
              {{ config.deepseek_configured ? 'DeepSeek 接口已就绪' : '尚未配置 DeepSeek API Key' }}
            </strong>
            <small>Pro: {{ config.deepseek_pro_model }} · Flash: {{ config.deepseek_flash_model }}</small>
            <small class="window-hint">
              <Clock :size="12" aria-hidden="true" />
              {{ config.deepseek_window.label }}（北京时间 {{ config.deepseek_window.beijing_time }}）
            </small>
          </div>
          <button type="button" class="stage1-btn ghost" @click="goToDeepSeekSettings">
            <Settings :size="14" aria-hidden="true" /> 前往配置
          </button>
        </section>

        <p v-if="config && !config.template_exists" class="stage1-error" role="alert">
          <AlertCircle :size="15" /> 缺少分镜 Excel 模板文件（{{ config.template_path }}），无法组装工作簿，请检查安装目录。
        </p>

        <p v-if="error" class="stage1-error" role="alert">
          <AlertCircle :size="15" /> {{ error }}
        </p>

        <!-- 新建任务视图 -->
        <template v-if="!activeTask">
          <input
            ref="fileInput"
            class="hidden-input"
            type="file"
            accept=".json"
            tabindex="-1"
            aria-hidden="true"
            :disabled="previewing || !!busyAction"
            @change="onFileInputChange"
          />
          <button
            type="button"
            class="stage1-dropzone"
            :class="{ dragging, busy: previewing, ready: !!preview }"
            :disabled="previewing || !!busyAction"
            @click="openFilePicker"
            @dragenter.prevent="dragging = !previewing"
            @dragover.prevent="dragging = !previewing"
            @dragleave="handleDragLeave"
            @drop.prevent="onDropFile"
          >
            <LoaderCircle v-if="previewing" class="spin" :size="20" aria-hidden="true" />
            <FileJson v-else-if="file" :size="20" aria-hidden="true" />
            <Upload v-else :size="20" aria-hidden="true" />
            <span v-if="previewing">正在校验 stage1_master.json…</span>
            <span v-else-if="file && preview">
              <strong>{{ file.name }}</strong>（{{ formatSize(file.size) }}）· 点击或拖拽更换
            </span>
            <span v-else>点击或拖拽上传 <code>stage1_master.json</code></span>
          </button>

          <section v-if="preview" class="stage1-section config-card">
            <div class="section-title">
              <strong>文件校验通过</strong>
              <span class="route-summary">
                {{ preview.shots }} 镜 · {{ preview.hero_shots }} HERO_HOOK · {{ preview.assets }} 资产 · 共 {{ preview.total_batches }} 批（Pro {{ preview.pro_batches }} / Flash {{ preview.flash_batches }}）
              </span>
            </div>

            <div class="stage1-form-grid">
              <label class="full">
                <span>关联配音任务（推荐，自动同步制作管理并复用口播字幕）</span>
                <select v-model="voiceTaskId" :disabled="loadingVoices || !!busyAction" @change="applyVoiceTitle">
                  <option value="">{{ loadingVoices ? '正在加载配音任务…' : '不关联配音任务' }}</option>
                  <option v-for="task in voiceTasks" :key="task.id" :value="task.id">{{ task.title }}</option>
                </select>
              </label>

              <p v-if="productionHint" class="production-hint full" role="status">{{ productionHint }}</p>
              <p v-if="voiceError" class="stage1-error full" role="alert">
                {{ voiceError }}
                <button type="button" class="stage1-btn ghost" @click="loadVoiceTasks">重试</button>
              </p>

              <label class="full">
                <span>项目标题（写入分镜文档）</span>
                <input
                  v-model="projectTitle"
                  :disabled="!!busyAction"
                  placeholder="默认取自关联配音或 stage1_master.json"
                  @input="projectTitleCustomized = true"
                />
              </label>

              <label class="full">
                <span>模型路由策略</span>
                <select v-model="routingMode" :disabled="!!busyAction">
                  <option value="hybrid">混合（推荐：前 3 分钟 HERO + QA 修复用 Pro，其余 Flash）</option>
                  <option value="all_pro">全量 Pro（最高质量）</option>
                  <option value="all_flash">全量 Flash（最低成本）</option>
                </select>
              </label>

              <label class="full">
                <span>执行时段（DeepSeek 空闲时段半价）</span>
                <select v-model="executionMode" :disabled="!!busyAction">
                  <option value="off_peak">空闲时段执行（默认，半价）</option>
                  <option value="immediate">立即执行（高峰时段按原价计费）</option>
                </select>
                <small class="field-hint">
                  北京时间周一至周五（不含中国法定节假日）09:00–12:00、14:00–18:00 为高峰时段，其余时段及周末、法定节假日全天均为空闲时段（半价）。
                </small>
              </label>

              <p v-if="willWaitForOffPeak" class="off-peak-hint full" role="status">
                <Clock :size="14" aria-hidden="true" />
                <span>
                  {{ config?.deepseek_window.label }}。提交后将先排队，进入空闲时段自动执行（半价）；如需提前运行，提交后可随时点击「立即执行」。
                </span>
              </p>

              <label class="stage1-checkbox-row full">
                <input v-model="autoImport" type="checkbox" :disabled="!!busyAction" />
                <span>QA 无异常时自动导入分镜管理（有异常时暂停等待人工确认，支持强制导入）</span>
              </label>
            </div>

            <details class="batch-details">
              <summary>高级选项与批次路由明细（{{ preview.total_batches }} 批）</summary>
              <div class="stage1-form-grid advanced-grid">
                <div class="full">
                  <span class="field-caption">手动指定原始 .srt 字幕（不关联配音或需覆盖时可选）</span>
                  <div class="stage1-srt-row">
                    <span class="srt-chip">{{ srtFile ? srtFile.name : (voiceTaskId ? '默认自动复用关联配音的口播字幕' : '未选择（使用字幕文本兜底哈希）') }}</span>
                    <input ref="srtInput" class="hidden-input" type="file" accept=".srt" @change="onSrtInputChange" />
                    <button type="button" class="stage1-btn ghost" :disabled="!!busyAction" @click="openSrtPicker">
                      <Upload :size="13" /> 选择 .srt
                    </button>
                    <button v-if="srtFile" type="button" class="stage1-btn ghost" :disabled="!!busyAction" @click="srtFile = null">
                      清除
                    </button>
                  </div>
                </div>
                <label>
                  <span>每批镜头数上限</span>
                  <input v-model.number="batchSize" type="number" min="5" max="30" :disabled="!!busyAction" />
                </label>
                <label>
                  <span>并发请求数</span>
                  <input v-model.number="concurrency" type="number" min="1" max="8" :disabled="!!busyAction" />
                </label>
                <label class="full">
                  <span>仅试跑前 N 批（留空 = 全量生成）</span>
                  <input v-model="maxBatchesText" type="number" min="1" max="200" :disabled="!!busyAction" placeholder="留空表示全量生成并入库" />
                </label>
              </div>
              <div class="batch-table-wrap">
                <table>
                  <thead>
                    <tr><th>批次</th><th>镜号</th><th>镜数</th><th>引用资产</th><th>模型</th><th>段落</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="b in preview.batches" :key="b.batch_id">
                      <td>{{ b.batch_id }}</td>
                      <td>{{ b.first_shot_id }}–{{ b.last_shot_id }}</td>
                      <td>{{ b.shot_count }}</td>
                      <td>{{ b.referenced_assets }}</td>
                      <td><span class="tier-pill" :class="b.tier">{{ b.tier.toUpperCase() }}</span></td>
                      <td>{{ b.sequence_titles.join(' / ') }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </details>

            <div class="action-row">
              <button type="button" class="stage1-btn primary" :disabled="!canSubmit" @click="submitTask">
                <LoaderCircle v-if="busyAction === 'submit'" class="spin" :size="15" />
                <Clock v-else-if="willWaitForOffPeak" :size="15" />
                <Play v-else :size="15" />
                {{
                  busyAction === 'submit'
                    ? '正在提交…'
                    : willWaitForOffPeak
                      ? '加入空闲时段队列（半价）'
                      : '开始后台生成分镜'
                }}
              </button>
            </div>
          </section>
        </template>

        <!-- 任务进度与审核视图 -->
        <template v-else>
          <section class="stage1-section progress-card">
            <div class="section-title">
              <strong>
                任务状态：{{ statusText(activeTask) }}
              </strong>
              <span>{{ activeTask.completed_batches }} / {{ activeTask.total_batches || 0 }} 批（{{ taskProgressPercent }}%）</span>
            </div>
            <progress :value="activeTask.completed_batches" :max="activeTask.total_batches || 1" />

            <div class="result-metrics">
              <span>路由：<strong>{{ activeTask.routing_mode }}</strong></span>
              <span>执行时段：<strong>{{ executionModeLabel(activeTask.execution_mode) }}</strong></span>
              <span>自动入库：<strong>{{ activeTask.auto_import ? '开启' : '关闭' }}</strong></span>
              <span>字幕：<strong>{{ activeTask.has_srt ? (activeTask.srt_name || '已关联') : '文本哈希' }}</strong></span>
              <span v-if="activeTask.result">已生成：<strong>{{ activeTask.result.authored_shots }}/{{ activeTask.result.total_shots }} 镜</strong></span>
              <span v-if="activeTask.result">QA：<strong>{{ activeTask.error_count }} 异常 / {{ activeTask.warning_count }} 告警</strong></span>
              <span v-if="activeTask.result">Pro Token：<strong>{{ activeTask.result.pro_usage.total_tokens.toLocaleString() }}</strong></span>
              <span v-if="activeTask.result">Flash Token：<strong>{{ activeTask.result.flash_usage.total_tokens.toLocaleString() }}</strong></span>
              <span v-if="activeTask.result">缓存命中：<strong>{{ (activeTask.result.pro_usage.prompt_cache_hit_tokens + activeTask.result.flash_usage.prompt_cache_hit_tokens).toLocaleString() }}</strong></span>
            </div>

            <p v-if="activeTask.error" class="stage1-error" role="alert">
              <AlertCircle :size="15" /> {{ activeTask.error }}
            </p>

            <div v-if="activeTask.waiting_for_off_peak" class="off-peak-banner" role="status">
              <span>
                <Clock :size="15" aria-hidden="true" />
                当前为 DeepSeek 高峰时段，已暂停等待空闲时段（半价）{{ formatClock(activeTask.next_off_peak_at) ? `，预计北京时间 ${formatClock(activeTask.next_off_peak_at)} 自动开始` : '' }}。
              </span>
              <button
                type="button"
                class="stage1-btn primary"
                :disabled="!!busyAction"
                @click="runActiveTaskNow"
              >
                <LoaderCircle v-if="busyAction === 'run_now'" class="spin" :size="14" />
                <Play v-else :size="14" />
                {{ busyAction === 'run_now' ? '切换中…' : '立即执行' }}
              </button>
            </div>

            <div v-if="activeTask.book_id && activeTask.status === 'succeeded'" class="imported-banner">
              <span><Check :size="15" /> 已导入到「分镜管理」，可直接进入参考资产与批量生图。</span>
              <button type="button" class="stage1-btn primary" @click="openGeneratedBook">
                打开分镜文档 <ArrowUpRight :size="14" />
              </button>
            </div>

            <div class="action-row">
              <button
                v-if="isTaskActive"
                type="button"
                class="stage1-btn ghost"
                :disabled="activeTask.cancelling || !!busyAction"
                @click="cancelActiveTask"
              >
                <Square :size="13" /> {{ activeTask.cancelling ? '正在停止…' : '取消任务' }}
              </button>

              <template v-if="!isTaskActive && activeTask.output_xlsx_exists && !activeTask.book_id">
                <button
                  type="button"
                  class="stage1-btn primary"
                  :disabled="!!busyAction"
                  @click="importActiveTaskBook"
                >
                  <LoaderCircle v-if="busyAction === 'import'" class="spin" :size="15" />
                  <CheckCircle2 v-else :size="15" />
                  {{ activeTask.error_count > 0 ? `强制导入分镜（忽略 ${activeTask.error_count} 个异常）` : '确认导入分镜管理' }}
                </button>
              </template>

              <a
                v-if="activeTask.output_xlsx_exists"
                class="stage1-btn ghost"
                :href="storyboardTaskOutputUrl(activeTask.id)"
                download
              >
                <ArrowDownToLine :size="14" /> 下载 .xlsx
              </a>

              <button
                v-if="!isTaskActive && activeTask.status !== 'succeeded'"
                type="button"
                class="stage1-btn ghost"
                :disabled="!!busyAction"
                @click="retryActiveTask(true)"
              >
                <RefreshCw :size="14" /> 断点续传
              </button>

              <button
                v-if="!isTaskActive && activeTask.status !== 'succeeded' && activeTask.checkpoint_batches > 0"
                type="button"
                class="stage1-btn ghost"
                :disabled="!!busyAction"
                @click="retryActiveTask(false)"
              >
                <RotateCcw :size="14" /> 清理断点重跑
              </button>

              <button
                v-if="!isTaskActive"
                type="button"
                class="stage1-btn danger-ghost"
                :disabled="!!busyAction"
                @click="removeActiveTask"
              >
                <Trash2 :size="14" /> 删除记录
              </button>
            </div>
          </section>

          <section v-if="qaErrors.length" class="stage1-section qa-card">
            <div class="section-title">
              <strong>QA 异常明细（{{ qaErrors.length }}）</strong>
              <small>可点击「断点续传」尝试修复，或确认后「强制导入」再在分镜工作台微调</small>
            </div>
            <ul class="qa-list">
              <li v-for="(item, idx) in qaErrors.slice(0, 30)" :key="idx">
                <strong>{{ item.object_id }}</strong>
                <span>{{ item.detail }}</span>
              </li>
            </ul>
          </section>

          <details v-if="qaWarnings.length" class="batch-details">
            <summary>QA 告警明细（{{ qaWarnings.length }}，不影响自动导入）</summary>
            <ul class="qa-list">
              <li v-for="(item, idx) in qaWarnings.slice(0, 30)" :key="idx">
                <strong>{{ item.object_id }}</strong>
                <span>{{ item.detail }}</span>
              </li>
            </ul>
          </details>

          <section v-if="activeTask.logs.length" class="stage1-section">
            <div class="section-title">
              <strong>执行日志</strong>
              <small v-if="isTaskActive">后台持续运行，关闭窗口不会中断</small>
            </div>
            <pre class="log-box">{{ activeTask.logs.join('\n') }}</pre>
          </section>
        </template>
      </template>
    </div>
  </dialog>
</template>

<style scoped>
.stage1-drawer {
  --drawer-width: 720px;
  display: flex;
  flex-direction: column;
}
.stage1-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex: none;
  padding: 20px 24px 16px;
  border-bottom: 1px solid var(--line, #e2e8f0);
}
.stage1-header h2 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 4px;
  font-size: 18px;
}
.stage1-header p {
  margin: 0;
  font-size: 13px;
  color: var(--ink-soft, #64748b);
}
.stage1-close {
  border: 0;
  background: transparent;
  padding: 6px;
  border-radius: 8px;
  cursor: pointer;
  color: var(--ink-soft, #64748b);
}
.stage1-close:hover {
  background: var(--surface-soft, #f1f5f9);
}
.stage1-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 18px 24px 28px;
  display: grid;
  align-content: start;
  gap: 14px;
}
.stage1-state {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 24px 0;
  color: var(--ink-soft, #64748b);
}
.stage1-config-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
}
.stage1-config-bar.warn {
  background: #fffbeb;
  border-color: #fde68a;
}
.stage1-config-bar strong {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}
.stage1-config-bar small {
  display: block;
  margin-top: 2px;
  font-size: 12px;
  color: var(--ink-soft, #64748b);
}
.stage1-config-bar .window-hint {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
}
.hidden-input {
  position: absolute;
  opacity: 0;
  width: 1px;
  height: 1px;
  pointer-events: none;
}
.stage1-dropzone {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  padding: 22px 16px;
  border: 1.5px dashed var(--line-strong, #cbd5e1);
  border-radius: 10px;
  background: var(--surface-soft, #f8fafc);
  color: var(--ink, #0f172a);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.stage1-dropzone:hover:not(:disabled),
.stage1-dropzone.dragging {
  border-color: var(--primary, #2563eb);
  background: var(--primary-soft, #eff6ff);
}
.stage1-dropzone.ready {
  border-style: solid;
  border-color: #86efac;
  background: #f0fdf4;
}
.stage1-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fff0f2;
  color: #a42335;
  font-size: 13px;
}
.stage1-section {
  display: grid;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 10px;
  background: var(--surface, #fff);
}
.section-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.section-title strong {
  font-size: 14px;
}
.section-title small,
.route-summary {
  font-size: 12px;
  color: var(--ink-soft, #64748b);
}
.stage1-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.stage1-form-grid label {
  display: grid;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
}
.stage1-form-grid .full {
  grid-column: 1 / -1;
}
.stage1-form-grid input[type='text'],
.stage1-form-grid input[type='number'],
.stage1-form-grid input:not([type]),
.stage1-form-grid select {
  box-sizing: border-box;
  width: 100%;
  min-height: 36px;
  padding: 6px 10px;
  border: 1px solid var(--line-strong, #cbd5e1);
  border-radius: 8px;
  background: var(--surface, #fff);
  color: var(--ink, #0f172a);
  font: inherit;
  font-weight: 400;
}
.stage1-checkbox-row {
  display: flex !important;
  align-items: center;
  gap: 8px;
  font-weight: 500 !important;
  cursor: pointer;
}
.production-hint {
  margin: 0;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--primary-soft, #eff6ff);
  color: #164eae;
  font-size: 12px;
}
.field-hint {
  font-size: 11.5px;
  font-weight: 400;
  color: var(--ink-soft, #64748b);
  line-height: 1.45;
}
.off-peak-hint {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  padding: 8px 10px;
  border-radius: 7px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  font-size: 12px;
}
.off-peak-hint svg {
  flex: none;
  margin-top: 1px;
}
.field-caption {
  display: block;
  margin-bottom: 5px;
  font-size: 12px;
  font-weight: 600;
}
.stage1-srt-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.srt-chip {
  flex: 1;
  min-width: 180px;
  padding: 6px 10px;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 8px;
  background: var(--surface-soft, #f8fafc);
  font-size: 12px;
  color: var(--ink-soft, #64748b);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.batch-details {
  border-top: 1px solid var(--line, #e2e8f0);
  padding-top: 10px;
}
.batch-details summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink-soft, #475569);
}
.advanced-grid {
  margin-top: 12px;
  margin-bottom: 12px;
}
.batch-table-wrap {
  max-height: 220px;
  overflow: auto;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 8px;
}
.batch-table-wrap table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.batch-table-wrap th,
.batch-table-wrap td {
  padding: 6px 8px;
  text-align: left;
  border-bottom: 1px solid var(--line, #e2e8f0);
}
.tier-pill {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}
.tier-pill.pro {
  background: #ede9fe;
  color: #5b21b6;
}
.tier-pill.flash {
  background: #e0f2fe;
  color: #0369a1;
}
.action-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.stage1-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  padding: 6px 14px;
  border-radius: 8px;
  border: 1px solid var(--line, #cbd5e1);
  background: var(--surface, #fff);
  color: var(--ink, #0f172a);
  font: inherit;
  font-size: 13px;
  font-weight: 600;
  text-decoration: none;
  cursor: pointer;
}
.stage1-btn.primary {
  background: var(--primary, #2563eb);
  border-color: var(--primary, #2563eb);
  color: #fff;
}
.stage1-btn.ghost:hover:not(:disabled) {
  background: var(--surface-soft, #f1f5f9);
}
.stage1-btn.danger-ghost {
  color: #b91c1c;
  border-color: #fecaca;
}
.stage1-btn.danger-ghost:hover:not(:disabled) {
  background: #fef2f2;
}
.stage1-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.progress-card progress {
  width: 100%;
  height: 8px;
}
.result-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  font-size: 12px;
  color: var(--ink-soft, #475569);
}
.off-peak-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
  font-size: 13px;
}
.off-peak-banner span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 500;
}
.imported-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 8px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 13px;
}
.imported-banner span {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}
.qa-card {
  border-color: #fecaca;
  background: #fffafb;
}
.qa-list {
  margin: 0;
  padding-left: 16px;
  display: grid;
  gap: 6px;
  font-size: 12px;
  max-height: 200px;
  overflow-y: auto;
}
.qa-list li {
  display: flex;
  gap: 8px;
}
.log-box {
  margin: 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: #0f172a;
  color: #e2e8f0;
  font-size: 11.5px;
  line-height: 1.5;
  max-height: 220px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.spin {
  animation: spin 0.9s linear infinite;
}
</style>
