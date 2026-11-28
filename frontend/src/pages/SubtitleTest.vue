<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { AudioLines, Check, ChevronDown, CircleAlert, Download, FileAudio, List, LoaderCircle, MessageSquare, Upload, X } from 'lucide-vue-next'
import { ApiError } from '../api/client'
import { downloadSubtitles, subtitleModes, testSubtitles, type SubtitleFile, type SubtitleMode } from '../api/forcedSubtitles'
import type { VoiceLanguage } from '../api/voices'

const MAX_AUDIO_BYTES = 100 * 1024 * 1024
const MAX_AUDIO_SECONDS = 300
const MAX_TEXT_LENGTH = 50000
const AUDIO_EXTENSIONS = '.wav,.mp3,.m4a,.flac,.ogg,.aac,.opus,.aiff,.aif,.wma,.webm,.m4b,.amr,.caf,.mp4,.oga,.mka'

const fileInput = ref<HTMLInputElement | null>(null)
const pickButton = ref<HTMLButtonElement | null>(null)
const replaceButton = ref<HTMLButtonElement | null>(null)
const player = ref<HTMLAudioElement | null>(null)
const audio = ref<File | null>(null)
const audioUrl = ref('')
const duration = ref<number | null>(null)
const previewUnavailable = ref(false)
const fileError = ref('')
const isDragging = ref(false)
const text = ref('')
const language = ref<VoiceLanguage>('zh-CN')
const running = ref<SubtitleMode | null>(null)
const results = ref<Partial<Record<SubtitleMode, SubtitleFile>>>({})
const errors = ref<Partial<Record<SubtitleMode, string>>>({})
const previewMode = ref<SubtitleMode | null>(null)
const resultNotice = ref('')
let active = true

const durationInvalid = computed(() => duration.value !== null && (duration.value <= 0 || duration.value > MAX_AUDIO_SECONDS))
const hasTranscript = computed(() => /[\p{L}\p{N}]/u.test(text.value))
const readiness = computed(() => {
  if (!audio.value && !hasTranscript.value) return '添加音频和逐字稿后即可生成。'
  if (!audio.value) return '请先添加测试音频。'
  if (durationInvalid.value) return '请更换为时长大于 0 秒且不超过 5 分钟的音频。'
  if (!hasTranscript.value) return '请输入包含文字或数字的逐字稿。'
  return ''
})
const preview = computed(() => previewMode.value ? results.value[previewMode.value] : undefined)
const cues = computed(() => {
  if (!preview.value) return []
  return preview.value.content.trim().split(/\r?\n\r?\n/).map((block) => {
    const [index, range, ...lines] = block.split(/\r?\n/)
    const [start = '', end = ''] = range?.split(' --> ') ?? []
    const match = /^(\d+):(\d{2}):(\d{2}),(\d{3})$/.exec(start)
    const seconds = match ? Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3]) + Number(match[4]) / 1000 : null
    return { index, start, end, seconds, text: lines.join('\n') }
  })
})
const hasTimedPreview = computed(() => cues.value.length > 0 && cues.value.every((cue) => cue.seconds !== null && cue.end && cue.text))
const audioSize = computed(() => {
  const bytes = audio.value?.size ?? 0
  return bytes >= 1024 * 1024 ? `${(bytes / (1024 * 1024)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`
})
const audioDuration = computed(() => {
  if (duration.value === null) return ''
  const seconds = Math.round(duration.value)
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
})

function inputsChanged() {
  if (Object.keys(results.value).length) resultNotice.value = '输入已修改，请重新生成字幕。'
  results.value = {}
  errors.value = {}
  previewMode.value = null
}

function setAudio(file: File | null) {
  if (audioUrl.value) URL.revokeObjectURL(audioUrl.value)
  audio.value = file
  audioUrl.value = file ? URL.createObjectURL(file) : ''
  duration.value = null
  previewUnavailable.value = false
  fileError.value = ''
  inputsChanged()
}

function acceptFiles(files: FileList | null) {
  if (running.value || !files?.length) return
  const file = files[0]
  if (files.length !== 1) fileError.value = '每次只能添加一个音频文件。'
  else if (file.size === 0) fileError.value = '文件为空，请选择有内容的音频。'
  else if (file.size > MAX_AUDIO_BYTES) fileError.value = '文件超过 100 MB，请压缩或截取后再添加。'
  else if (!file.type.startsWith('audio/') && !AUDIO_EXTENSIONS.split(',').some((extension) => file.name.toLowerCase().endsWith(extension))) {
    fileError.value = '请选择音频文件，例如 WAV、MP3、M4A 或 FLAC。'
  } else setAudio(file)
}

function chooseAudio(event: Event) {
  const input = event.target as HTMLInputElement
  const hadAudio = !!audio.value
  acceptFiles(input.files)
  input.value = ''
  if (!hadAudio && audio.value) void nextTick(() => replaceButton.value?.focus())
}

function removeAudio() {
  setAudio(null)
  void nextTick(() => pickButton.value?.focus())
}

function dragOver(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  event.dataTransfer.dropEffect = running.value ? 'none' : 'copy'
  isDragging.value = !running.value
}

function dragLeave(event: DragEvent) {
  if (event.relatedTarget instanceof Node && (event.currentTarget as HTMLElement).contains(event.relatedTarget)) return
  isDragging.value = false
}

function dropAudio(event: DragEvent) {
  if (!event.dataTransfer?.types.includes('Files')) return
  event.preventDefault()
  isDragging.value = false
  acceptFiles(event.dataTransfer.files)
}

function updateDuration(event: Event) {
  const seconds = (event.target as HTMLAudioElement).duration
  duration.value = Number.isFinite(seconds) ? seconds : null
}

function seek(seconds: number | null) {
  if (player.value && seconds !== null) player.value.currentTime = seconds
}

function preventUnload(event: BeforeUnloadEvent) {
  event.preventDefault()
  event.returnValue = true
}

function generationLabel(mode: SubtitleMode) {
  if (running.value === mode) return '正在对齐…'
  if (errors.value[mode]) return '重试生成'
  return results.value[mode] ? '重新生成' : '生成 SRT'
}

async function generate(mode: SubtitleMode) {
  if (!audio.value || readiness.value || running.value) return
  running.value = mode
  delete errors.value[mode]
  resultNotice.value = ''
  window.addEventListener('beforeunload', preventUnload)
  try {
    const result = await testSubtitles(audio.value, text.value, language.value, mode)
    if (!active) return
    results.value[mode] = result
    previewMode.value = mode
  } catch (cause) {
    if (!active) return
    errors.value[mode] = cause instanceof ApiError && cause.status === undefined && cause.message === 'Network Error'
      ? '无法连接本地 Engine，请确认后端已启动，然后重试。'
      : cause instanceof Error ? cause.message : '字幕生成失败，请重试。'
  } finally {
    running.value = null
    window.removeEventListener('beforeunload', preventUnload)
  }
}

onBeforeRouteLeave(() => !running.value || window.confirm('字幕正在对齐。离开后将无法在此页查看本次结果，确定离开吗？'))

onBeforeUnmount(() => {
  active = false
  if (audioUrl.value) URL.revokeObjectURL(audioUrl.value)
  window.removeEventListener('beforeunload', preventUnload)
})
</script>

<template>
  <section class="subtitle-page">
    <header class="page-heading taf-view-heading">
      <h1>字幕对齐测试</h1>
      <p>用口播音频和对应的逐字稿生成带时间码的 SRT，并试听核对字幕位置。</p>
    </header>

    <div class="workspace">
      <section class="alignment-panel" aria-labelledby="source-title">
        <h2 id="source-title">测试素材</h2>
        <div class="panel-body source-fields">
          <div class="source-field">
            <h3>口播音频</h3>
            <input ref="fileInput" type="file" hidden :accept="'audio/*,' + AUDIO_EXTENSIONS" :disabled="!!running" @change="chooseAudio">
            <div
              class="audio-drop" :class="{ dragging: isDragging, loaded: audio }"
              @dragover="dragOver" @dragleave="dragLeave" @drop="dropAudio"
            >
              <template v-if="audio">
                <div class="file-row">
                  <span class="file-icon"><FileAudio :size="20" aria-hidden="true" /></span>
                  <div class="file-info">
                    <strong :title="audio.name">{{ audio.name }}</strong>
                    <span>{{ audioSize }}<template v-if="audioDuration"> · {{ audioDuration }}</template></span>
                  </div>
                  <button ref="replaceButton" class="quiet" type="button" aria-label="更换音频" :disabled="!!running" @click="fileInput?.click()">更换</button>
                  <button class="quiet icon-button" type="button" aria-label="移除音频" :disabled="!!running" @click="removeAudio">
                    <X :size="17" aria-hidden="true" />
                  </button>
                </div>
                <audio
                  v-if="!previewUnavailable" :key="audioUrl" ref="player" controls preload="metadata" :src="audioUrl" aria-label="口播音频预览"
                  @durationchange="updateDuration" @error="previewUnavailable = true"
                />
                <p v-else class="help">浏览器无法试听此文件，仍可提交给本地引擎解码。</p>
              </template>
              <template v-else>
                <span class="upload-icon"><Upload :size="22" aria-hidden="true" /></span>
                <button ref="pickButton" class="pick-button" type="button" aria-describedby="audio-requirements" @click="fileInput?.click()">选择音频</button>
                <p class="help">也可将音频拖到这里</p>
              </template>
            </div>
            <p id="audio-requirements" class="help">如 WAV、MP3、M4A 或 FLAC，最长 5 分钟，最大 100 MB。</p>
            <p v-if="fileError" class="feedback danger" role="alert"><CircleAlert :size="16" aria-hidden="true" /><span>{{ fileError }}<template v-if="audio"> 当前音频未更换。</template></span></p>
            <p v-if="durationInvalid" class="feedback danger" role="alert"><CircleAlert :size="16" aria-hidden="true" />音频时长须大于 0 秒且不超过 5 分钟。</p>
          </div>

          <div class="source-field">
            <label for="alignment-language">口播语言</label>
            <div class="language-select">
              <select id="alignment-language" v-model="language" :disabled="!!running" @change="inputsChanged">
                <option value="zh-CN">普通话</option>
                <option value="en-US">英语</option>
                <option value="yue-HK">粤语</option>
              </select>
              <ChevronDown :size="16" aria-hidden="true" />
            </div>
          </div>

          <div class="source-field">
            <label for="alignment-transcript">原始逐字稿</label>
            <textarea
              id="alignment-transcript" v-model="text" rows="8" :maxlength="MAX_TEXT_LENGTH" :readonly="!!running"
              aria-describedby="transcript-help" placeholder="粘贴与音频口播一致的原稿" @input="inputsChanged"
            />
            <div class="field-footer">
              <p id="transcript-help" class="help">按原始分段时每段占一行。按口播拆分时请保留原稿标点。</p>
              <span class="help character-count">{{ text.length.toLocaleString('zh-CN') }} / 50,000</span>
            </div>
          </div>
        </div>
      </section>

      <section class="alignment-panel" aria-labelledby="output-title">
        <h2 id="output-title">字幕生成与预览</h2>
        <div class="panel-body output-body">
          <p v-if="readiness" class="help readiness">{{ readiness }}</p>
          <div class="modes">
            <article v-for="mode in subtitleModes" :key="mode.id" class="mode" :class="{ selected: previewMode === mode.id }">
              <div class="mode-heading">
                <span class="mode-icon"><component :is="mode.id === 'original' ? List : MessageSquare" :size="18" aria-hidden="true" /></span>
                <div>
                  <h3>{{ mode.label }}</h3>
                  <p class="help">{{ mode.description }}</p>
                </div>
              </div>

              <div class="mode-actions">
                <button
                  type="button" :class="results[mode.id] ? 'secondary' : 'primary'"
                  :disabled="!!readiness || !!running" :aria-label="`${mode.label} · ${generationLabel(mode.id)}`"
                  @click="generate(mode.id)"
                >
                  <LoaderCircle v-if="running === mode.id" class="spinner" :size="16" aria-hidden="true" />
                  {{ generationLabel(mode.id) }}
                </button>
                <template v-if="results[mode.id]">
                  <button class="secondary" type="button" :aria-label="`预览${mode.label}结果`" :aria-pressed="previewMode === mode.id" @click="previewMode = mode.id">预览</button>
                  <button class="primary" type="button" :aria-label="`下载${mode.label} SRT`" @click="downloadSubtitles(results[mode.id]!)">
                    <Download :size="16" aria-hidden="true" />下载 SRT
                  </button>
                </template>
              </div>
              <p v-if="errors[mode.id]" class="feedback danger" role="alert">
                <CircleAlert :size="16" aria-hidden="true" />
                <span>{{ errors[mode.id] }}<template v-if="results[mode.id]"> 仍可下载上次生成的 SRT。</template></span>
              </p>
              <p v-else-if="running === mode.id" class="help" role="status">正在上传音频并在本地对齐，首次加载模型可能需要等待。</p>
              <p v-else-if="results[mode.id]" class="generation-success" role="status"><Check :size="15" aria-hidden="true" />SRT 已生成</p>
            </article>
          </div>

          <p v-if="resultNotice" class="help" role="status">{{ resultNotice }}</p>
          <section v-if="preview" class="preview" aria-labelledby="preview-title">
            <div class="preview-heading">
              <h3 id="preview-title">{{ subtitleModes.find((mode) => mode.id === previewMode)?.label }}预览</h3>
              <span v-if="hasTimedPreview" class="help">{{ cues.length }} 条字幕</span>
            </div>
            <p class="help filename">{{ preview.filename }}</p>
            <ol v-if="hasTimedPreview" class="cue-list" tabindex="0" aria-label="字幕条目">
              <li v-for="(cue, index) in cues" :key="index">
                <div class="cue-heading">
                  <span class="cue-index">{{ cue.index }}</span>
                  <button
                    v-if="duration !== null && !previewUnavailable" class="time-link" type="button"
                    :aria-label="`定位第 ${cue.index} 条字幕，${cue.start}`" title="定位到此处" @click="seek(cue.seconds)"
                  >{{ cue.start }}</button>
                  <span v-else class="cue-time">{{ cue.start }}</span>
                  <span class="cue-time">→ {{ cue.end }}</span>
                </div>
                <p>{{ cue.text }}</p>
              </li>
            </ol>
            <pre v-else tabindex="0" aria-label="SRT 原文">{{ preview.content }}</pre>
            <p v-if="hasTimedPreview && duration !== null && !previewUnavailable" class="help seek-hint">点击起始时间可定位到音频对应位置。</p>
          </section>
          <div v-else class="preview-empty">
            <AudioLines :size="21" aria-hidden="true" />
            <p class="help">生成后可在这里核对字幕时间和正文。</p>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.subtitle-page { color: var(--ink); container-type: inline-size; }
.page-heading { margin-bottom: 22px; }
.page-heading h1 { margin: 0 0 7px; font-size: 27px; line-height: 1.2; }
.page-heading p, .help { color: #526178; font-size: 13px; line-height: 1.5; margin: 0; }
.workspace { display: grid; grid-template-columns: minmax(0, 1.08fr) minmax(0, 1fr); gap: 18px; align-items: start; }
.alignment-panel { min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); box-shadow: var(--shadow-card); }
.alignment-panel > h2 { padding: 16px 19px; margin: 0; border-bottom: 1px solid var(--line); font-size: 16px; }
.panel-body { padding: 18px; display: grid; min-width: 0; }
.source-fields { gap: 18px; }
.output-body { gap: 13px; }
.source-field { display: grid; gap: 7px; min-width: 0; }
h3, label { font-size: 14px; font-weight: 700; margin: 0; }
.audio-drop { display: grid; justify-items: center; gap: 7px; padding: 18px 12px; border: 1px dashed #9eafc6; border-radius: var(--radius-md); background: #f7faff; }
.audio-drop.loaded { justify-items: stretch; padding: 10px; }
.audio-drop.dragging { border-color: var(--primary); background: var(--primary-soft); outline: 2px solid #becfff; outline-offset: -2px; }
.upload-icon, .file-icon, .mode-icon { display: grid; place-items: center; border-radius: 9px; background: var(--primary-soft); color: var(--primary); flex: none; }
.upload-icon, .file-icon { width: 38px; height: 38px; }
.mode-icon { width: 34px; height: 34px; }
.file-row, .field-footer, .preview-heading { display: flex; align-items: center; gap: 8px; }
.file-info { display: grid; gap: 2px; flex: 1; min-width: 0; }
.file-info strong { font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-info span { font-size: 12px; color: #526178; }
audio { width: 100%; height: 42px; }
select, textarea { width: 100%; min-width: 0; font: inherit; font-size: 14px; color: inherit; background: var(--surface); border: 1px solid var(--line-strong); border-radius: var(--radius-sm); padding: 9px 11px; }
.language-select { position: relative; }
.language-select svg { position: absolute; right: 11px; top: 50%; transform: translateY(-50%); color: #526178; pointer-events: none; }
select { min-height: 40px; appearance: none; padding-right: 35px; }
textarea { min-height: 145px; resize: vertical; line-height: 1.6; }
textarea[readonly] { background: var(--surface-soft); }
.field-footer { align-items: start; justify-content: space-between; flex-wrap: wrap; gap: 3px 10px; }
.character-count { margin-left: auto; white-space: nowrap; font-variant-numeric: tabular-nums; }
.readiness { background: var(--surface-soft); border-radius: var(--radius-sm); padding: 8px 10px; }
.modes { display: grid; gap: 10px; }
.mode { min-width: 0; display: grid; gap: 10px; border: 1px solid var(--line); border-radius: var(--radius-md); padding: 12px; }
.mode.selected { border-color: #a9bfff; }
.mode-heading { display: flex; gap: 10px; align-items: flex-start; }
.mode-heading h3 { margin-bottom: 3px; }
.mode-actions { display: flex; flex-wrap: wrap; gap: 7px; }
button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; padding: 6px 11px; min-height: 36px; font: inherit; font-size: 13px; font-weight: 650; border: 1px solid transparent; border-radius: var(--radius-sm); background: transparent; color: inherit; cursor: pointer; }
button:disabled { opacity: .58; cursor: not-allowed; }
button:focus-visible, select:focus-visible, textarea:focus-visible, .cue-list:focus-visible, pre:focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.pick-button, .secondary { background: var(--surface); border-color: var(--line-strong); }
.secondary[aria-pressed="true"] { color: var(--primary); border-color: #a9bfff; background: var(--primary-soft); }
.pick-button:hover, .secondary:hover:not(:disabled), .quiet:hover:not(:disabled), .time-link:hover { background: var(--primary-soft); }
.primary { background: var(--primary); color: #fff; }
.primary:hover:not(:disabled) { background: var(--primary-hover); }
.quiet { color: #405571; padding-inline: 7px; }
.icon-button { width: 36px; }
.feedback, .generation-success { display: flex; align-items: flex-start; gap: 6px; margin: 0; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.feedback svg, .generation-success svg { flex: none; margin-top: 2px; }
.danger { color: #9b2539; background: #fff2f3; border-radius: var(--radius-sm); padding: 7px 9px; }
.generation-success { color: #09734e; }
.spinner { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.preview { min-width: 0; border-top: 1px solid var(--line); padding-top: 12px; }
.preview-heading { justify-content: space-between; flex-wrap: wrap; }
.filename { overflow-wrap: anywhere; margin: 3px 0 8px; }
.cue-list, pre { margin: 0; padding: 0; max-height: 320px; overflow: auto; overscroll-behavior: contain; border: 1px solid var(--line); border-radius: var(--radius-sm); background: var(--surface-soft); }
.cue-list { list-style: none; }
.cue-list li { padding: 7px 10px; }
.cue-list li + li { border-top: 1px solid var(--line); }
.cue-list p, pre { overflow-wrap: anywhere; white-space: pre-wrap; }
.cue-list p { margin: 2px 0 0; font-size: 14px; line-height: 1.5; }
.cue-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 3px 7px; }
.cue-index, .cue-time, .time-link { font-size: 12px; font-variant-numeric: tabular-nums; color: #526178; }
.time-link { min-height: 28px; padding: 2px 5px; color: var(--primary); text-decoration: underline; text-underline-offset: 2px; }
.seek-hint { margin-top: 7px; }
pre { padding: 10px; font-size: 12px; }
.preview-empty { display: flex; align-items: center; gap: 8px; color: #526178; padding: 10px; border-radius: var(--radius-sm); background: var(--surface-soft); }
@container (max-width: 770px) { .workspace { grid-template-columns: minmax(0, 1fr); } }
@container (max-width: 450px) {
  .panel-body { padding: 14px; }
  textarea { height: 155px; }
}
@media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
</style>
