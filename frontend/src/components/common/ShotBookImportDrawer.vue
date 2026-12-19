<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { AlertCircle, Check, FileSpreadsheet, LoaderCircle, RefreshCw, Upload, X } from 'lucide-vue-next'
import {
  getBookProduction, importBook, listShotBookVoiceTasks, previewBook, type ImportPreview, type ShotBook, type ShotBookVoiceTask,
} from '../../api/shotBooks'
import { showToast } from '../../services/feedback'

const emit = defineEmits<{ close: []; imported: [book: ShotBook] }>()
const dialog = ref<HTMLDialogElement>()
const file = ref<File>()
const preview = ref<ImportPreview>()
const projectTitle = ref('')
const voiceTaskId = ref('')
const voiceTasks = ref<ShotBookVoiceTask[]>([])
const selectedVoice = computed(() => voiceTasks.value.find(task => task.id === voiceTaskId.value))
const productionHint = computed(() => {
  if (!selectedVoice.value) return ''
  const production = selectedVoice.value.production
  if (!production) return '这个配音任务没有视频制作记录。'
  if (production.published) return `「${production.title}」已发布，仍保留原有制作记录。`
  if (production.book_id) return `「${production.title}」已有分镜文档。可在「制作管理」中更换关联。`
  return `导入成功后，自动关联「${production.title}」并将分镜 Excel 更新为已导入。`
})
const loadingVoices = ref(false)
const voiceError = ref('')
const action = ref<'preview' | 'import'>()
const error = ref('')
const dragging = ref(false)
const previewHeading = ref<HTMLElement>()
const titleInput = ref<HTMLInputElement>()
const fileInput = ref<HTMLInputElement>()
const canImport = computed(() => !!preview.value && (preview.value.imported || !!projectTitle.value.trim()))
const fileSizeText = computed(() => (file.value ? formatFileSize(file.value.size) : ''))
const fileState = computed<'checking' | 'imported' | 'ready' | 'failed' | null>(() => {
  if (!file.value) return null
  if (action.value === 'preview') return 'checking'
  if (preview.value?.imported) return 'imported'
  if (preview.value) return 'ready'
  if (error.value) return 'failed'
  return null
})
let backdropPointerDown = false

onMounted(() => dialog.value?.showModal())

function formatFileSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1).replace(/\.0$/, '')} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`
}

function close() {
  if (!action.value) dialog.value?.close()
}

function trackBackdrop(event: PointerEvent) {
  const bounds = dialog.value?.getBoundingClientRect()
  backdropPointerDown = event.target === dialog.value && !!bounds && event.clientX < bounds.left
}

function openFilePicker() {
  if (action.value) return
  fileInput.value?.click()
}

function handleDragLeave(event: DragEvent) {
  const current = event.currentTarget
  const related = event.relatedTarget
  if (current instanceof HTMLElement && related instanceof Node && current.contains(related)) return
  dragging.value = false
}

function chooseFile(next?: File) {
  if (!next || action.value) return
  if (!next.name.toLowerCase().endsWith('.xlsx') || next.size > 10 * 1024 * 1024 || !next.size) {
    error.value = '请选择非空的 .xlsx 工作簿，文件大小不得超过 10 MB。' + (file.value ? '当前工作簿未更换。' : '')
    return
  }
  error.value = ''
  preview.value = undefined
  projectTitle.value = ''
  voiceTaskId.value = ''
  file.value = next
  void runPreview()
}

function selectFile(event: Event) {
  const input = event.target as HTMLInputElement
  chooseFile(input.files?.[0])
  input.value = ''
}

function dropFile(event: DragEvent) {
  dragging.value = false
  chooseFile(event.dataTransfer?.files[0])
}

async function loadVoiceTasks() {
  loadingVoices.value = true
  voiceError.value = ''
  try {
    voiceTasks.value = await listShotBookVoiceTasks()
  } catch (reason) {
    voiceError.value = (reason as Error).message
  } finally {
    loadingVoices.value = false
  }
}

function applyVoiceTitle() {
  projectTitle.value = selectedVoice.value?.title ?? preview.value?.book.project_title ?? ''
  error.value = ''
}

async function runPreview() {
  if (!file.value || action.value) return
  action.value = 'preview'
  error.value = ''
  preview.value = undefined
  try {
    preview.value = await previewBook(file.value)
    projectTitle.value = preview.value.book.project_title
    if (!preview.value.imported && !loadingVoices.value) void loadVoiceTasks()
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    action.value = undefined
    await nextTick()
    if (titleInput.value) titleInput.value.focus()
    else previewHeading.value?.focus()
  }
}

async function confirmImport() {
  if (!file.value || action.value || !canImport.value) return
  action.value = 'import'
  error.value = ''
  try {
    const book = preview.value?.imported ? preview.value.book :
      await importBook(file.value, projectTitle.value.trim(), voiceTaskId.value)
    if (!preview.value?.imported && voiceTaskId.value) {
      void getBookProduction(book.id).then(production => {
        if (production) showToast({
          title: '分镜已关联视频制作记录',
          description: `「${production.title}」的分镜 Excel 状态为已导入。`,
          tone: 'success',
        })
      }).catch(() => {})
    }
    emit('imported', book)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    action.value = undefined
  }
}
</script>

<template>
  <dialog ref="dialog" class="shot-import-drawer taf-drawer" aria-labelledby="shot-import-title" @cancel.prevent="close" @close="emit('close')"
    @pointerdown="trackBackdrop" @click.self="backdropPointerDown && close()">
    <header class="import-header">
      <div>
        <h2 id="shot-import-title">导入分镜</h2>
        <p>选择工作簿后自动校验，确认即可导入镜头、字幕和参考资产。</p>
      </div>
      <button type="button" class="close-import" aria-label="关闭导入分镜" :disabled="!!action" autofocus @click="close"><X :size="18" aria-hidden="true" /></button>
    </header>
    <div class="import-body">
      <input ref="fileInput" class="file-input" type="file" accept=".xlsx" tabindex="-1" aria-hidden="true" :disabled="!!action" @change="selectFile">
      <button v-if="!file" type="button" class="drop-zone" :class="{ dragging, locked: !!action }" :disabled="!!action"
        @click="openFilePicker" @dragenter.prevent="dragging = !action" @dragover.prevent="dragging = !action"
        @dragleave="handleDragLeave" @drop.prevent="dropFile">
        <Upload :size="27" aria-hidden="true" />
        <strong>点击或将 Excel 工作簿拖到这里</strong>
        <small>.xlsx · 最大 10 MB</small>
        <span class="drop-action">选择文件</span>
      </button>
      <button v-else type="button" class="drop-zone compact" :class="[{ dragging, locked: !!action }, fileState ? `state-${fileState}` : '']"
        :disabled="!!action" :aria-label="`已选择 ${file.name}，点击或拖拽以更换文件`"
        @click="openFilePicker" @dragenter.prevent="dragging = !action" @dragover.prevent="dragging = !action"
        @dragleave="handleDragLeave" @drop.prevent="dropFile">
        <span class="file-icon" aria-hidden="true">
          <LoaderCircle v-if="fileState === 'checking'" class="spin" :size="20" />
          <FileSpreadsheet v-else :size="20" />
        </span>
        <span class="file-meta">
          <strong class="file-name">{{ file.name }}</strong>
          <span class="file-sub">
            <span v-if="fileState === 'checking'" class="status-pill checking">正在校验工作簿…</span>
            <span v-else-if="fileState === 'imported'" class="status-pill ready"><Check :size="13" aria-hidden="true" /> 已导入</span>
            <span v-else-if="fileState === 'ready'" class="status-pill ready"><Check :size="13" aria-hidden="true" /> 校验通过</span>
            <span v-else-if="fileState === 'failed'" class="status-pill failed"><AlertCircle :size="13" aria-hidden="true" /> 校验失败</span>
            <small v-if="fileSizeText">{{ fileSizeText }}</small>
          </span>
        </span>
        <span v-if="!action" class="drop-action">更换文件</span>
      </button>
      <small v-if="!file" class="format-note">支持格式 tubeaifolw.storyboard.v1</small>

      <div v-if="action === 'preview'" class="checking-panel" role="status" aria-live="polite">
        <LoaderCircle class="spin" :size="20" aria-hidden="true" />
        <div>
          <strong>正在自动校验工作簿…</strong>
          <p>正在解析镜头、字幕、参考资产与格式规范，请稍候。</p>
        </div>
      </div>

      <template v-else-if="preview">
        <section class="import-card">
          <div v-if="preview.imported" class="preview-heading">
            <h3 ref="previewHeading" tabindex="-1">{{ preview.book.project_title }}</h3>
            <span><Check :size="15" aria-hidden="true" /> 已导入</span>
          </div>
          <template v-else>
            <label class="document-name voice-choice">
              关联配音（可选）
              <select v-model="voiceTaskId" :disabled="!!action || loadingVoices || !!voiceError" @change="applyVoiceTitle">
                <option value="">{{ loadingVoices ? '正在加载配音任务…' : '不关联配音' }}</option>
                <option v-for="task in voiceTasks" :key="task.id" :value="task.id">{{ task.title }}</option>
              </select>
            </label>
            <p v-if="productionHint" class="production-hint" role="status">{{ productionHint }}</p>
            <p v-if="voiceError" role="status">
              {{ voiceError }}
              <button type="button" :disabled="!!action" @click="loadVoiceTasks">重试</button>
            </p>
            <label class="document-name">
              文档名称
              <input ref="titleInput" v-model="projectTitle" type="text" required :readonly="!!action" @input="error = ''">
            </label>
          </template>
          <p v-if="preview.book.source_name || preview.book.aspect_ratio" class="source-meta">{{ [preview.book.source_name, preview.book.aspect_ratio].filter(Boolean).join(' · ') }}</p>
        </section>
        <h3 class="section-heading">将导入的内容</h3>
        <dl class="metrics">
          <div><dt>镜头</dt><dd>{{ preview.shots }}</dd></div>
          <div><dt>字幕</dt><dd>{{ preview.cues }}</dd></div>
          <div><dt>参考资产</dt><dd>{{ preview.assets }}</dd></div>
          <div><dt>审核提醒</dt><dd>{{ preview.warnings }}</dd></div>
        </dl>
        <p v-if="preview.warnings" class="import-warnings">可在「审核提醒」查看 {{ preview.warnings }} 条提醒。</p>
      </template>

      <div v-if="error" class="import-error" role="alert">
        <p>{{ error }}</p>
        <button v-if="file && !preview && !action" type="button" class="retry-btn" @click="runPreview">
          <RefreshCw :size="14" aria-hidden="true" /> 重新校验
        </button>
      </div>
    </div>
    <footer class="import-footer">
      <button type="button" :disabled="!!action" @click="close">取消</button>
      <button type="button" class="primary" :disabled="!canImport || !!action" @click="confirmImport">
        {{ action === 'import' ? '正在保存…' : action === 'preview' ? '正在校验…' : preview?.imported ? '打开现有分镜' : '确认导入' }}
      </button>
    </footer>
  </dialog>
</template>

<style scoped>
.shot-import-drawer[open] { display: flex; flex-direction: column; animation: import-drawer-slide .18s ease-out; }
@keyframes import-drawer-slide { from { transform: translateX(100%); } }
@keyframes spin { to { transform: rotate(360deg); } }
.spin { animation: spin .9s linear infinite; }
@media (prefers-reduced-motion: reduce) {
  .shot-import-drawer[open], .spin { animation: none; }
}
.import-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 22px 24px; border-bottom: 1px solid var(--line); }
.import-header h2 { margin: 0; font-size: 20px; }
.import-header p { margin: 4px 0 0; color: var(--ink-soft); font-size: 13px; }
.close-import { display: inline-grid; place-items: center; flex: none; width: 36px; height: 36px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: inherit; cursor: pointer; }
.close-import:hover:not(:disabled) { background: var(--surface-soft); }
.close-import:disabled { opacity: .52; cursor: default; }
.import-body { flex: 1; overflow: auto; overscroll-behavior: contain; padding: 20px 24px; }
.preview-heading span { display: inline-flex; gap: 7px; align-items: center; }
.import-card { padding: 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; margin-bottom: 18px; }
.drop-zone { display: grid; width: 100%; position: relative; justify-items: center; gap: 12px; padding: 36px 14px; border: 1px dashed var(--line-strong); background: var(--surface-soft); color: var(--ink); border-radius: 9px; cursor: pointer; text-align: center; overflow-wrap: anywhere; font: inherit; transition: background-color .15s ease, border-color .15s ease; }
.drop-zone:hover:not(:disabled), .drop-zone.dragging { background: var(--primary-soft); border-color: var(--primary); }
.drop-zone.locked, .drop-zone:disabled { opacity: 1; cursor: default; }
.drop-zone:focus-visible { outline: 2px solid var(--primary); outline-offset: 3px; }
.drop-zone > svg, .file-icon svg { color: var(--primary); }
.drop-zone small, .import-card p, dt { color: var(--ink-soft); }
.drop-action { display: inline-flex; align-items: center; justify-content: center; min-height: 34px; padding: 6px 13px; color: var(--ink); background: var(--surface); border: 1px solid var(--line); border-radius: 8px; font-size: 13px; font-weight: 500; flex: none; }
.drop-zone:hover:not(:disabled) .drop-action { border-color: var(--primary); color: var(--primary); }
.drop-zone.compact { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; margin-bottom: 16px; text-align: left; }
.drop-zone.compact.state-failed { border-color: #f1b6bf; background: #fff8f9; }
.drop-zone.compact.state-failed:hover:not(:disabled), .drop-zone.compact.state-failed.dragging { background: var(--primary-soft); border-color: var(--primary); }
.file-icon { display: inline-grid; place-items: center; flex: none; width: 38px; height: 38px; border-radius: 8px; background: var(--surface); border: 1px solid var(--line); }
.file-meta { display: grid; gap: 4px; flex: 1; min-width: 0; }
.file-name { font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-sub { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 12px; }
.status-pill { display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: 999px; font-size: 12px; font-weight: 600; }
.status-pill.checking { color: #1747a7; background: var(--primary-soft); }
.status-pill.ready { color: #176044; background: #eaf8f1; }
.status-pill.failed { color: #a42335; background: #ffe8ec; }
.checking-panel { display: flex; align-items: flex-start; gap: 12px; padding: 16px; border: 1px solid var(--line); border-radius: 10px; background: var(--surface-soft); color: var(--ink); }
.checking-panel svg { flex: none; margin-top: 2px; color: var(--primary); }
.checking-panel strong { display: block; font-size: 14px; }
.checking-panel p { margin: 4px 0 0; font-size: 13px; color: var(--ink-soft); }
.file-input { position: absolute; opacity: 0; width: 1px; height: 1px; pointer-events: none; }
.import-footer { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 16px 24px; border-top: 1px solid var(--line); }
.import-footer button { min-height: 36px; padding: 7px 13px; color: var(--ink); background: var(--surface); border: 1px solid var(--line); border-radius: 8px; cursor: pointer; }
.import-footer .primary { background: var(--primary); color: white; border-color: var(--primary); font-weight: 650; }
.import-footer button:disabled, .import-card button:disabled { opacity: .52; cursor: default; }
.format-note { display: block; margin-top: 12px; color: var(--ink-soft); overflow-wrap: anywhere; }
.document-name { display: grid; gap: 6px; font-weight: 600; }
.voice-choice { margin-bottom: 12px; }
.import-card .production-hint { margin:0 0 12px; padding:8px 10px; border-radius:7px; background:var(--primary-soft); color:#164eae; font-size:12px; overflow-wrap:anywhere; }
.document-name input { box-sizing: border-box; width: 100%; min-height: 38px; padding: 8px 10px; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); color: var(--ink); font-weight: 400; }
.source-meta { margin: 12px 0 0; font-size: 13px; }
.section-heading { margin: 0; font-size: 15px; }
.import-warnings { color: #89500a; background: #fff2db; padding: 10px; border-radius: 8px; margin: 14px 0 0; }
.preview-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.preview-heading h3 { margin: 0; font-size: 20px; overflow-wrap: anywhere; }
.preview-heading span { color: #176044; background: #eaf8f1; padding: 5px 7px; border-radius: 6px; font-size: 12px; }
.metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin: 12px 0 0; }
.metrics div { padding: 10px; background: var(--surface-soft); border-radius: 7px; }
.metrics dd { margin: 3px 0 0; font-size: 21px; font-weight: 650; }
.import-error { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; margin-top: 14px; color: #a42335; background: #fff0f2; padding: 10px 12px; border-radius: 8px; }
.import-error p { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; flex: 1; }
.retry-btn { display: inline-flex; align-items: center; gap: 5px; flex: none; min-height: 30px; padding: 4px 10px; border: 1px solid #f1b6bf; border-radius: 6px; background: var(--surface); color: #a42335; font-size: 12px; font-weight: 600; cursor: pointer; }
.retry-btn:hover { background: #fff8f9; }
</style>
