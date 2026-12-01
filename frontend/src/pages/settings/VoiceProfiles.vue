<script setup lang="ts">
import { onBeforeRouteLeave } from 'vue-router'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  ChevronLeft,
  ChevronRight,
  Copy,
  Download,
  Ellipsis,
  Mic2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
  X,
} from 'lucide-vue-next'

import { API_BASE_URL } from '../../api/client'
import {
  createVoice,
  deleteVoice,
  duplicateVoice as duplicateVoiceProfile,
  listVoices,
  updateVoice,
  type VoiceLanguage,
  type VoiceProfile,
  type VoiceTtsEngine,
} from '../../api/voices'
import AudioPlayer from '../../components/common/AudioPlayer.vue'
import { confirmAction, feedbackState, showToast, usePageFeedback } from '../../services/feedback'
import { formatDuration } from '../../utils/time'
import { DEFAULT_ENGINE_BY_LANGUAGE, TTS_ENGINE_LABELS } from '../../utils/tts'

const voices = ref<VoiceProfile[]>([])
const selectedVoiceId = ref('')
const drawerOpen = ref(false)
watch(drawerOpen, (open, _, onCleanup) => {
  const app = document.getElementById('app')
  if (!open || !app) return
  const wasInert = app.inert
  app.inert = true
  onCleanup(() => { app.inert = wasInert })
}, { flush: 'sync' })
const name = ref('')
const ttsEngine = ref<VoiceTtsEngine>('index_tts')
const language = ref<VoiceLanguage>('zh-CN')
const referenceAudioText = ref('')
const cosyvoiceSpeed = ref(1)
const audioFile = ref<File | null>(null)
const audioInput = ref<HTMLInputElement | null>(null)
const audioError = ref('')
const draggingAudio = ref(false)
const saveError = ref('')
const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const error = ref('')
const message = ref('')
usePageFeedback(error, message, { errorTitle: '音色操作失败', messageTitle: '音色状态' })
const search = ref('')
const searchInput = ref<HTMLInputElement | null>(null)
const engineFilter = ref('')
const languageFilter = ref<VoiceLanguage | ''>('')
const quickFilter = ref<'all' | 'missing' | 'ready' | 'recent'>('all')
const page = ref(1)
const pageSize = ref(10)
const hasFilters = computed(() => Boolean(search.value.trim() || engineFilter.value || languageFilter.value || quickFilter.value !== 'all'))
const openActionsId = ref('')
const activePreviewId = ref('')
const activePreview = computed(() => voices.value.find(voice => voice.id === activePreviewId.value))
const listPlayer = ref<InstanceType<typeof AudioPlayer> | null>(null)
const listPlaying = ref(false)
const listMuted = ref(false)
const durations = ref<Record<string, number>>({})
watch(() => activePreview.value?.updated_at, () => { listPlaying.value = false }, { flush: 'sync' })
watch(drawerOpen, (open) => {
  if (open) listPlayer.value?.pause()
})

const selectedVoice = computed(() => voices.value.find((item) => item.id === selectedVoiceId.value) || null)
const filteredVoices = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return voices.value.filter((voice) => {
    const matchesKeyword = !keyword || [voice.name, voice.original_filename, engineLabel(voice.tts_engine)]
      .some((value) => value.toLowerCase().includes(keyword))
    const matchesEngine = !engineFilter.value || voice.tts_engine === engineFilter.value
    const matchesLanguage = !languageFilter.value || voice.language === languageFilter.value
    const hasText = Boolean(voice.reference_audio_text.trim())
    const matchesText = quickFilter.value === 'ready' ? hasText : quickFilter.value !== 'missing' || !hasText
    const matchesRecent = quickFilter.value !== 'recent' || new Date(voice.created_at).getTime() >= Date.now() - 7 * 24 * 60 * 60 * 1000
    return matchesKeyword && matchesEngine && matchesLanguage && matchesText && matchesRecent
  })
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredVoices.value.length / pageSize.value)))
watch(totalPages, (total) => { page.value = Math.min(page.value, total) })
const pagedVoices = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredVoices.value.slice(start, start + pageSize.value)
})
const textReadyCount = computed(() => voices.value.filter((voice) => voice.reference_audio_text.trim()).length)
const exceptionCount = computed(() => voices.value.length - textReadyCount.value)
const recentCount = computed(() => {
  const threshold = Date.now() - 7 * 24 * 60 * 60 * 1000
  return voices.value.filter((voice) => new Date(voice.created_at).getTime() >= threshold).length
})
const quickFilters = computed(() => [
  { id: 'all', label: '全部音色', count: voices.value.length },
  { id: 'missing', label: '缺少参考文本', count: exceptionCount.value },
  { id: 'ready', label: '有参考文本', count: textReadyCount.value },
  { id: 'recent', label: '近 7 日新增', count: recentCount.value },
] as const)
const savedDraft = ref('')
const drawerHeading = ref<HTMLElement>()
let drawerTrigger: HTMLElement | null = null
const draftSnapshot = computed(() => JSON.stringify([name.value, ttsEngine.value, language.value, referenceAudioText.value, cosyvoiceSpeed.value]))
const dirty = computed(() => drawerOpen.value && (draftSnapshot.value !== savedDraft.value || Boolean(audioFile.value)))
const drawerTitle = computed(() => selectedVoice.value ? '音色编辑' : '新建音色')
const referenceTextRequired = computed(() => ttsEngine.value === 'cosyvoice')
const saveRequirement = computed(() => {
  if (!name.value.trim()) return '请输入音色名称'
  if (!selectedVoice.value && !audioFile.value) return '请选择参考音频'
  if (referenceTextRequired.value && !referenceAudioText.value.trim()) return '请填写参考音频的逐字稿'
  return ''
})
const storedEngine = computed(() => {
  const voice = selectedVoice.value
  if (voice && (voice.language || 'zh-CN') === language.value
      && voice.tts_engine !== DEFAULT_ENGINE_BY_LANGUAGE[language.value] && voice.tts_engine !== 'qwen3_tts') {
    return voice.tts_engine
  }
})
const previewUrl = computed(() => {
  if (audioFile.value) return URL.createObjectURL(audioFile.value)
  return selectedVoice.value ? audioUrl(selectedVoice.value) : ''
})

function engineLabel(engine: VoiceTtsEngine) {
  return TTS_ENGINE_LABELS[engine]
}

function updateEngineForLanguage() {
  if (ttsEngine.value !== 'qwen3_tts') ttsEngine.value = DEFAULT_ENGINE_BY_LANGUAGE[language.value]
}

watch(previewUrl, (url, previous) => {
  if (url !== previous && previous.startsWith('blob:')) URL.revokeObjectURL(previous)
}, { flush: 'post' })

function languageLabel(value: VoiceLanguage) {
  return value === 'en-US' ? '英文' : value === 'yue-HK' ? '粤语' : '中文'
}

function audioUrl(voice: VoiceProfile) {
  return `${API_BASE_URL}/voices/${voice.id}/audio?v=${encodeURIComponent(voice.updated_at)}`
}

function formatDate(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
}

async function togglePreview(voice: VoiceProfile) {
  if (activePreviewId.value === voice.id) {
    await listPlayer.value?.togglePlayback()
    return
  }
  listPlayer.value?.pause()
  listPlaying.value = false
  activePreviewId.value = voice.id
  await nextTick()
  if (activePreviewId.value === voice.id && !drawerOpen.value) await listPlayer.value?.play()
}

function closePreview() {
  listPlayer.value?.pause()
  listPlaying.value = false
  activePreviewId.value = ''
}

function dismissPreview() {
  const row = document.getElementById(`voice-preview-${activePreviewId.value}`)
  closePreview()
  if (row) row.focus()
  else searchInput.value?.focus()
}

function reportPlaybackError() {
  showToast({ title: '无法试听参考音频', description: '请检查参考音频文件后重试。', tone: 'danger' })
}

function closeActionsOnBlur(event: FocusEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) openActionsId.value = ''
}

function closeActionsFromKeyboard(event: KeyboardEvent) {
  if (!openActionsId.value) return
  event.stopPropagation()
  const trigger = (event.currentTarget as HTMLElement).querySelector('button')
  trigger?.focus()
  openActionsId.value = ''
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    voices.value = await listVoices()
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : '音色列表加载失败'
  } finally {
    loading.value = false
  }
}

async function canDiscard() {
  if (saving.value) return false
  return !dirty.value || await confirmAction({
    title: '有未保存的音色修改',
    description: '继续会丢弃当前音色草稿。',
    confirmText: '放弃修改并继续',
    tone: 'warning',
  })
}

function beforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

function showDrawer(trigger?: HTMLElement) {
  if (trigger) drawerTrigger = trigger
  audioError.value = ''
  saveError.value = ''
  draggingAudio.value = false
  savedDraft.value = draftSnapshot.value
  drawerOpen.value = true
  void nextTick(() => drawerHeading.value?.focus())
}

async function editVoice(voice: VoiceProfile, event: MouseEvent) {
  const trigger = event.currentTarget as HTMLElement
  if (drawerOpen.value && selectedVoiceId.value === voice.id) {
    drawerHeading.value?.focus()
    return
  }
  if (await canDiscard()) openEditor(voice, trigger)
}

function openEditor(voice: VoiceProfile, trigger?: HTMLElement) {
  selectedVoiceId.value = voice.id
  name.value = voice.name
  ttsEngine.value = voice.tts_engine
  language.value = voice.language || 'zh-CN'
  referenceAudioText.value = voice.reference_audio_text
  cosyvoiceSpeed.value = voice.cosyvoice_speed
  audioFile.value = null
  error.value = ''
  message.value = ''
  showDrawer(trigger)
}

async function openCreate(event: MouseEvent) {
  const trigger = event.currentTarget as HTMLElement
  if (drawerOpen.value && !selectedVoiceId.value) {
    drawerHeading.value?.focus()
    return
  }
  if (!await canDiscard()) return
  selectedVoiceId.value = ''
  name.value = ''
  language.value = 'zh-CN'
  ttsEngine.value = DEFAULT_ENGINE_BY_LANGUAGE[language.value]
  referenceAudioText.value = ''
  cosyvoiceSpeed.value = 1
  audioFile.value = null
  error.value = ''
  message.value = ''
  showDrawer(trigger)
}

async function requestClose() {
  if (feedbackState.confirm) return
  if (await canDiscard()) closeDrawer()
}

function handleDrawerKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && !event.defaultPrevented) {
    // The browser handles Escape first while a native picker is open.
    const drawer = event.currentTarget as HTMLElement
    if (CSS.supports('selector(select:open)') && drawer.querySelector('select:open')) return
    event.stopPropagation()
    void requestClose()
  }
  if (event.key !== 'Tab') return
  const controls = Array.from((event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(
    'button:enabled, a[href], input:enabled:not([hidden]), select:enabled, textarea:enabled, summary',
  )).filter(control => control.getClientRects().length > 0)
  const first = controls[0]
  const last = controls[controls.length - 1]
  const focused = document.activeElement
  if (first && last && (event.shiftKey ? focused === first || focused === drawerHeading.value : focused === last)) {
    event.preventDefault()
    const nextControl = event.shiftKey ? last : first
    nextControl.focus()
  }
}

function closeDrawer() {
  drawerOpen.value = false
  audioFile.value = null
  if (drawerTrigger?.isConnected) drawerTrigger.focus()
  drawerTrigger = null
}

function selectAudio(event: Event) {
  const input = event.target as HTMLInputElement
  if (input.files?.length) setAudio(input.files)
  input.value = ''
}

function dropAudio(event: DragEvent) {
  draggingAudio.value = false
  if (event.dataTransfer?.files.length) setAudio(event.dataTransfer.files)
}

function setAudio(files: FileList) {
  const file = files[0]
  audioError.value = ''
  if (files.length > 1) audioError.value = '每次请选择一个参考音频文件'
  else if (!/\.(wav|mp3|flac|m4a)$/i.test(file.name)) audioError.value = '请选择 WAV、MP3、FLAC 或 M4A 文件'
  else if (!file.size || file.size > 100 * 1024 * 1024) audioError.value = '请选择非空且不超过 100 MB 的音频文件'
  else audioFile.value = file
}

function clearAudio() {
  audioFile.value = null
  audioError.value = ''
}

async function save() {
  if (saving.value || !dirty.value || saveRequirement.value) return
  if (!Number.isFinite(cosyvoiceSpeed.value) || cosyvoiceSpeed.value < 0.5 || cosyvoiceSpeed.value > 2) {
    saveError.value = '语速必须在 0.5 到 2.0 之间'
    return
  }
  saving.value = true
  saveError.value = ''
  try {
    const input = {
      name: name.value.trim(),
      tts_engine: ttsEngine.value,
      language: language.value,
      reference_audio_text: referenceAudioText.value.trim(),
      cosyvoice_speed: cosyvoiceSpeed.value,
      file: audioFile.value,
    }
    const saved = selectedVoiceId.value
      ? await updateVoice(selectedVoiceId.value, input)
      : await createVoice(input)
    voices.value = selectedVoiceId.value
      ? voices.value.map(voice => voice.id === saved.id ? saved : voice)
      : [saved, ...voices.value]
    openEditor(saved)
    showToast({ title: '保存成功', description: `“${saved.name}”的音色配置已更新。`, tone: 'success' })
  } catch (err) {
    saveError.value = err instanceof Error ? err.message : '音色保存失败'
  } finally {
    saving.value = false
  }
}

async function duplicateVoice(voice: VoiceProfile | null = selectedVoice.value, trigger?: HTMLElement) {
  if (!voice || !await canDiscard()) return
  saving.value = true
  error.value = ''
  try {
    const duplicated = await duplicateVoiceProfile(voice.id)
    await load()
    openEditor(voices.value.find((voice) => voice.id === duplicated.id) || duplicated, trigger)
    showToast({ title: '音色已复制', description: `已创建“${duplicated.name}”。`, tone: 'success' })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '复制音色失败'
    showToast({ title: '复制失败', description: error.value, tone: 'danger' })
  } finally {
    saving.value = false
  }
}

function selectQuickFilter(filter: typeof quickFilter.value) {
  quickFilter.value = filter
  page.value = 1
}

function runRowAction(voice: VoiceProfile, event: MouseEvent, action: 'duplicate' | 'delete') {
  const trigger = (event.currentTarget as HTMLElement).closest('.voice-row-actions')?.querySelector('button')
  trigger?.focus()
  openActionsId.value = ''
  if (action === 'duplicate') void duplicateVoice(voice, trigger ?? undefined)
  else void remove(voice)
}

function clearSearch() {
  if (!search.value) return
  search.value = ''
  page.value = 1
  searchInput.value?.focus()
}

async function remove(voice: VoiceProfile) {
  if (saving.value) return
  const confirmed = await confirmAction({
    eyebrow: '删除参考音色',
    title: `删除音色“${voice.name}”？`,
    description: '删除后，新建配音计划时将无法选择这份音色。',
    confirmText: '删除音色',
    tone: 'danger',
  })
  if (!confirmed) return
  saving.value = true
  try {
    await deleteVoice(voice.id)
    if (activePreviewId.value === voice.id) closePreview()
    if (selectedVoiceId.value === voice.id) closeDrawer()
    await load()
    showToast({ title: '参考音色已删除', description: `“${voice.name}”已从音色库移除。`, tone: 'success' })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '音色删除失败'
    showToast({ title: '删除失败', description: error.value, tone: 'danger' })
  } finally {
    saving.value = false
  }
}

function resetFilters() {
  search.value = ''
  engineFilter.value = ''
  languageFilter.value = ''
  quickFilter.value = 'all'
  page.value = 1
}

onBeforeRouteLeave(canDiscard)
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void load()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  if (previewUrl.value.startsWith('blob:')) URL.revokeObjectURL(previewUrl.value)
})
</script>

<template>
  <section class="voice-center" :class="{ 'has-player': activePreview }">
    <header class="voice-page-header taf-view-heading">
      <div>
        <h1>音色中心</h1>
      </div>
      <div class="voice-header-actions">
        <button class="voice-primary" type="button" @click="openCreate"><Plus :size="17" /> 新建音色</button>
      </div>
    </header>

    <div v-if="loadError" class="taf-state">
      <p role="alert">{{ loadError }}</p><button type="button" :disabled="loading" @click="load">重新加载</button>
    </div>
    <div v-if="loading || voices.length || !loadError" class="voice-table-card">
      <div v-if="voices.length" class="voice-quick-filters" role="group" aria-label="快捷筛选">
        <button v-for="filter in quickFilters" :key="filter.id" type="button" :aria-pressed="quickFilter === filter.id" @click="selectQuickFilter(filter.id)">
          {{ filter.label }} <span>{{ filter.count }}</span>
        </button>
      </div>

      <div v-if="voices.length" class="voice-toolbar" role="group" aria-label="搜索和筛选音色">
        <div class="voice-search" role="search">
          <Search :size="17" aria-hidden="true" />
          <input ref="searchInput" v-model="search" type="search" aria-label="搜索音色" placeholder="搜索音色名称、文件或引擎" @input="page = 1" @keydown.esc="!$event.isComposing && clearSearch()" />
          <button v-if="search" class="search-clear" type="button" aria-label="清空搜索" title="清空搜索" @click="clearSearch"><X :size="16" /></button>
        </div>
        <div class="voice-filters">
          <select v-model="engineFilter" :class="{ 'is-filtered': engineFilter }" aria-label="配音引擎筛选" @change="page = 1"><option value="">全部引擎</option><option value="index_tts">IndexTTS</option><option value="moss_tts">MOSS-TTS</option><option value="cosyvoice">CosyVoice</option><option value="qwen3_tts">Qwen3-TTS（兼容）</option></select>
          <select v-model="languageFilter" :class="{ 'is-filtered': languageFilter }" aria-label="语言筛选" @change="page = 1"><option value="">全部语言</option><option value="zh-CN">中文</option><option value="en-US">英文</option><option value="yue-HK">粤语</option></select>
        </div>
        <div class="voice-toolbar-actions">
          <button v-if="hasFilters" class="clear-filters" type="button" @click="resetFilters">重置</button>
          <button class="voice-refresh" aria-label="刷新音色" type="button" :disabled="loading || saving" @click="load()"><RefreshCw :size="16" :class="{ spin: loading }" /> 刷新</button>
        </div>
      </div>

      <div v-if="pagedVoices.length" class="voice-table-head">
        <span>音色 / 原始文件</span><span>引擎 / 语言</span><span>参考文本</span><span>配音计划</span><span>试听</span><span>最近更新</span><span>操作</span>
      </div>
      <div v-if="loading && !voices.length" class="voice-table-empty" role="status"><RefreshCw class="spin" :size="22" /> 正在加载音色…</div>
      <div v-else-if="!pagedVoices.length" class="voice-table-empty"><Mic2 :size="25" /><strong>{{ voices.length ? '没有匹配的音色' : '尚未创建音色' }}</strong><button v-if="voices.length" type="button" @click="resetFilters">清除筛选</button><button v-else type="button" @click="openCreate">新建第一个音色</button></div>
      <article v-for="(voice, index) in pagedVoices" v-else :key="voice.id" class="voice-table-row" :class="{ 'is-playing': voice.id === activePreviewId && listPlaying }">
        <button class="voice-name" type="button" :aria-label="`编辑音色 ${voice.name}`" @click="editVoice(voice, $event)">
          <i :class="`avatar-${index % 5}`"><Mic2 :size="16" /></i>
          <span><strong :title="voice.name">{{ voice.name }}</strong><small :title="voice.original_filename">{{ voice.original_filename }}</small></span>
        </button>
        <span><strong>{{ engineLabel(voice.tts_engine) }}</strong><small class="voice-language">{{ languageLabel(voice.language || 'zh-CN') }}</small></span>
        <span><b class="voice-badge" :class="voice.reference_audio_text.trim() ? 'green' : 'orange'">{{ voice.reference_audio_text.trim() ? '已填写' : '未填写' }}</b></span>
        <span class="voice-usage"><span class="voice-usage-label">配音计划数</span>{{ voice.usage_count || 0 }}</span>
        <span class="table-audio">
          <audio :key="audioUrl(voice)" :src="audioUrl(voice)" preload="metadata" @loadedmetadata="durations[audioUrl(voice)] = ($event.target as HTMLAudioElement).duration"></audio>
          <button :id="`voice-preview-${voice.id}`" class="row-play" type="button" :aria-label="`${voice.id === activePreviewId && listPlaying ? '暂停' : '试听'} ${voice.name}`" @click="togglePreview(voice)">
            <Pause v-if="voice.id === activePreviewId && listPlaying" :size="15" fill="currentColor" /><Play v-else :size="15" fill="currentColor" />
          </button>
          <span class="voice-duration">{{ formatDuration(durations[audioUrl(voice)], '—') }}</span>
        </span>
        <span class="voice-date" :title="new Date(voice.updated_at).toLocaleString('zh-CN')"><span class="voice-usage-label">最近更新</span>{{ formatDate(voice.updated_at) }}</span>
        <div class="voice-row-actions">
          <button type="button" @click="editVoice(voice, $event)">编辑</button>
          <div class="voice-more" @focusout="closeActionsOnBlur" @keydown.esc="closeActionsFromKeyboard">
            <button type="button" :aria-label="`更多操作 ${voice.name}`" :aria-expanded="openActionsId === voice.id" @click="openActionsId = openActionsId === voice.id ? '' : voice.id"><Ellipsis :size="17" /></button>
            <div v-if="openActionsId === voice.id" class="voice-more-panel" role="group" aria-label="音色操作">
              <button type="button" @click="runRowAction(voice, $event, 'duplicate')"><Copy :size="14" /> 复制音色</button>
              <button class="danger" type="button" @click="runRowAction(voice, $event, 'delete')"><Trash2 :size="14" /> 删除音色</button>
            </div>
          </div>
        </div>
      </article>
      <footer v-if="filteredVoices.length" class="voice-pagination">
        <span role="status">{{ hasFilters ? `匹配 ${filteredVoices.length} / ${voices.length} 条` : `共 ${voices.length} 条` }}</span>
        <div><button type="button" :disabled="page <= 1" aria-label="上一页" @click="page--"><ChevronLeft :size="15" /></button><span class="active">{{ page }}</span><span>/ {{ totalPages }}</span><button type="button" :disabled="page >= totalPages" aria-label="下一页" @click="page++"><ChevronRight :size="15" /></button></div>
        <select v-model="pageSize" aria-label="每页音色数" @change="page = 1"><option :value="10">10 条/页</option><option :value="20">20 条/页</option><option :value="50">50 条/页</option></select>
      </footer>
    </div>
    <div v-if="activePreview" class="voice-preview-bar" role="region" aria-label="参考音频播放器">
      <div class="voice-preview-label voice-name">
        <i><Mic2 :size="16" /></i>
        <span><strong :title="activePreview.name">{{ activePreview.name }}</strong><small>{{ listPlaying ? '正在试听参考音频' : '参考音频试听' }}</small></span>
      </div>
      <AudioPlayer ref="listPlayer" :key="audioUrl(activePreview)" v-model:muted="listMuted" :src="audioUrl(activePreview)" volume-control @playing-change="listPlaying = $event" @playback-error="reportPlaybackError" />
      <button class="icon-button preview-close" type="button" aria-label="关闭试听" @click="dismissPreview"><X :size="17" /></button>
    </div>
  </section>
  <Teleport to="body">
    <Transition name="drawer">
      <div v-if="drawerOpen" class="voice-overlay" @mousedown.self.prevent @click.self="requestClose">
        <aside class="voice-drawer" role="dialog" aria-modal="true" aria-labelledby="voice-drawer-heading" :inert="saving" @keydown="handleDrawerKeydown">
          <header><div><h2 id="voice-drawer-heading" ref="drawerHeading" tabindex="-1">{{ drawerTitle }}</h2></div><button type="button" aria-label="关闭音色编辑" @click="requestClose"><X :size="18" /></button></header>
          <div class="drawer-content">
            <section class="drawer-section">
              <h2>基本信息</h2>
              <div class="drawer-field-row">
                <div class="drawer-field">
                  <label for="voice-language">语言</label>
                  <select id="voice-language" v-model="language" @change="updateEngineForLanguage">
                    <option value="zh-CN">中文</option><option value="en-US">英文</option><option value="yue-HK">粤语</option>
                  </select>
                </div>
                <div class="drawer-field">
                  <label for="voice-engine">配音引擎</label>
                  <select id="voice-engine" v-model="ttsEngine">
                    <option :value="DEFAULT_ENGINE_BY_LANGUAGE[language]">{{ engineLabel(DEFAULT_ENGINE_BY_LANGUAGE[language]) }}（推荐）</option>
                    <option value="qwen3_tts">Qwen3-TTS</option>
                    <option v-if="storedEngine" :value="storedEngine">{{ engineLabel(storedEngine) }}（已保存）</option>
                  </select>
                </div>
              </div>
              <label class="drawer-field"><span>音色名称 <b class="required-mark" aria-hidden="true">*</b></span><input v-model="name" required maxlength="120" placeholder="例如：纪录片女声" /></label>
            </section>

            <section class="drawer-section">
              <h2>参考音频 <b v-if="!selectedVoice" class="required-mark" aria-hidden="true">*</b></h2>
              <AudioPlayer v-if="previewUrl" :key="previewUrl" class="reference-card" :src="previewUrl" compact @playback-error="reportPlaybackError">
                <template #default="{ duration }">
                  <div class="reference-file">
                    <strong :title="audioFile?.name || selectedVoice?.original_filename">{{ audioFile?.name || selectedVoice?.original_filename }}</strong>
                    <small>{{ duration }}</small>
                  </div>
                  <button type="button" aria-label="替换参考音频" @click="audioInput?.click()">替换</button>
                  <button v-if="audioFile" type="button" aria-label="撤销选择" title="撤销选择" @click="clearAudio"><X :size="15" /></button>
                  <a v-else-if="selectedVoice" :href="audioUrl(selectedVoice)" :download="selectedVoice.original_filename" aria-label="下载原文件" title="下载原文件"><Download :size="14" /></a>
                </template>
              </AudioPlayer>
              <button v-else class="audio-drop" :class="{ 'is-dragging': draggingAudio }" type="button"
                @click="audioInput?.click()" @dragover.prevent="draggingAudio = true"
                @dragleave="draggingAudio = false" @drop.prevent="dropAudio">
                <Upload :size="18" />
                <span><strong>选择文件或拖入参考音频</strong><small>WAV / MP3 / FLAC / M4A，最大 100 MB</small></span>
              </button>
              <input ref="audioInput" hidden type="file" accept=".wav,.mp3,.flac,.m4a" aria-label="选择参考音频文件" @change="selectAudio" />
              <p v-if="audioError" class="inline-error" role="alert">{{ audioError }}</p>
            </section>

            <section class="drawer-section">
              <h2><label for="voice-reference-text">参考文本</label><b v-if="referenceTextRequired" class="required-mark" aria-hidden="true">*</b><small>{{ referenceTextRequired ? '' : '选填 · ' }}{{ referenceAudioText.length }} / 300</small></h2>
              <textarea id="voice-reference-text" v-model="referenceAudioText" :required="referenceTextRequired" maxlength="300" rows="4" placeholder="填写参考音频中实际说出的文字"></textarea>
              <p v-if="referenceTextRequired" class="field-hint">CosyVoice 需要填写参考音频的逐字稿。</p>
            </section>

            <details v-if="referenceTextRequired" class="drawer-section">
              <summary>引擎参数</summary>
              <label class="speed-control"><span>语速</span><input v-model.number="cosyvoiceSpeed" type="range" min="0.5" max="2" step="0.05" /><b>{{ cosyvoiceSpeed.toFixed(2) }}×</b></label>
            </details>
            <section v-if="selectedVoice" class="drawer-section"><h2>关联配音计划</h2><div class="project-relation"><span>已保存计划：<strong>{{ selectedVoice.usage_count || 0 }}</strong></span><span>生成中计划：<strong>{{ selectedVoice.running_plan_count || 0 }}</strong></span></div></section>
          </div>
          <footer>
            <p v-if="saveError" class="inline-error" role="alert">{{ saveError }}</p>
            <div class="drawer-actions">
              <button v-if="selectedVoice" class="delete" type="button" @click="remove(selectedVoice)"><Trash2 :size="15" /> 删除音色</button>
              <button v-if="selectedVoice" class="copy" type="button" @click="duplicateVoice()"><Copy :size="15" /> 复制音色</button>
              <button class="cancel" type="button" @click="requestClose">取消</button>
              <button class="save" type="button" :disabled="saving || !dirty || Boolean(saveRequirement)" @click="save">{{ saving ? '保存中…' : '保存音色' }}</button>
            </div>
          </footer>
        </aside>
      </div>
    </Transition>
  </Teleport>
</template>


<style scoped>
.voice-center {
  color: var(--ink);
  container-type: inline-size;
  min-width: 0;
}
.voice-page-header, .voice-toolbar, .voice-filters, .voice-toolbar-actions, .voice-pagination, .drawer-actions {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.voice-center .voice-page-header {
  background: transparent;
  border: 0;
  justify-content: space-between;
  margin: 0;
  min-height: 94px;
  padding: 18px 0;
}
.voice-center .voice-page-header > div:first-child { flex: 1 1 auto; }
.voice-page-header h1 { margin: 0; }
.voice-primary, .drawer-actions .save {
  align-items: center;
  background: var(--primary);
  border-radius: 8px;
  color: white;
  display: inline-flex;
  font-weight: 650;
  gap: 7px;
  justify-content: center;
  min-height: 40px;
  padding: 8px 14px;
}
.voice-center.has-player { padding-bottom: 92px; }
.voice-quick-filters {
  border-bottom: 1px solid #e7ecf3;
  display: flex;
  flex-wrap: wrap;
  gap: 0 24px;
  padding-inline: 18px;
}
.voice-quick-filters button {
  align-items: center;
  background: transparent;
  border: 0;
  border-bottom: 2px solid transparent;
  border-radius: 0;
  color: #52637a;
  display: inline-flex;
  gap: 7px;
  min-height: 50px;
  padding: 0;
  white-space: nowrap;
}
.voice-quick-filters button:hover,
.voice-quick-filters button[aria-pressed="true"] { color: var(--primary); }
.voice-quick-filters button[aria-pressed="true"] { border-color: var(--primary); }
.voice-quick-filters button span {
  background: #eef2f7;
  border-radius: 6px;
  font-size: 11px;
  padding: 2px 7px;
}
.voice-quick-filters button[aria-pressed="true"] span { background: var(--primary-soft); }
.voice-toolbar { padding: 12px 18px; }
.voice-search {
  align-items: center;
  background: var(--surface-soft);
  border: 1px solid var(--line-strong);
  border-radius: 9px;
  color: var(--ink-soft);
  display: flex;
  flex: 1 1 265px;
  gap: 8px;
  max-width: 360px;
  min-height: 40px;
  min-width: 0;
  padding-inline: 11px 5px;
}
.voice-search > svg { flex: none; }
.voice-search input {
  background: transparent;
  border: 0;
  flex: 1;
  min-height: 36px;
  min-width: 0;
  padding: 0;
}
.voice-search input:focus { box-shadow: none; outline: none; }
.voice-search input::-webkit-search-cancel-button { display: none; }
.voice-search:focus-within {
  background: var(--surface);
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-soft);
}
.search-clear {
  background: transparent;
  border-radius: 6px;
  color: var(--ink-soft);
  display: grid;
  flex: none;
  height: 28px;
  min-height: 28px;
  padding: 0;
  place-items: center;
  width: 28px;
}
.search-clear:hover { background: var(--primary-soft); color: var(--primary); }
.voice-filters { gap: 6px; min-width: 0; }
.voice-toolbar select { border-radius: 8px; min-height: 40px; min-width: 0; }
.voice-toolbar select.is-filtered {
  background-color: var(--primary-soft);
  border-color: #a2bdf0;
  color: #164580;
  font-weight: 650;
}
.voice-toolbar-actions { gap: 6px; margin-inline-start: auto; }
.clear-filters, .voice-refresh, .icon-button, .voice-row-actions button,
.reference-card button:not(.audio-player-toggle), .reference-card a, .voice-pagination button,
.drawer-actions button, .voice-drawer > header button {
  align-items: center;
  background: #fff;
  border: 1px solid #dfe5ed;
  border-radius: 7px;
  color: var(--ink);
  display: inline-flex;
  gap: 5px;
  justify-content: center;
  min-height: 34px;
  padding: 5px 9px;
}
.icon-button, .voice-row-actions button, .voice-drawer > header button { min-width: 34px; }
.voice-toolbar-actions button { min-height: 40px; white-space: nowrap; }
.clear-filters:hover, .voice-refresh:hover, .icon-button:hover, .voice-row-actions button:hover,
.reference-card button:not(.audio-player-toggle):hover, .reference-card a:hover, .voice-pagination button:hover,
.drawer-actions button:not(.save):hover, .voice-drawer > header button:hover { background: #eff5ff; }
.voice-table-card { background: #fff; border: 1px solid #dfe5ef; border-radius: 12px; box-shadow: 0 2px 5px #172b4d08; }
.voice-table-head, .voice-table-row {
  align-items: center;
  display: grid;
  gap: 12px;
  grid-template-columns: minmax(0, 2.5fr) minmax(90px, 1.05fr) minmax(76px, 1fr) 72px minmax(88px, .85fr) 92px 88px;
  padding: 10px 18px;
}
.voice-table-head { background: #f7f9fc; border-top: 1px solid #edf0f5; color: var(--ink-soft); font-weight: 650; }
.voice-table-row { border-top: 1px solid #edf0f5; }
.voice-center .voice-table-row { font-size: 14px; min-height: 70px; }
.voice-table-row:hover { background: #f7faff; }
.voice-table-row.is-playing { background: #f2f6ff; box-shadow: inset 3px 0 var(--primary); }
.voice-table-row > * { min-width: 0; }
.voice-name {
  align-items: center;
  background: transparent;
  color: var(--ink);
  display: flex;
  gap: 8px;
  padding: 0;
  text-align: left;
}
.voice-name:hover strong { color: var(--primary); text-decoration: underline; }
.voice-name i {
  align-items: center;
  background: #e8efff;
  border-radius: 8px;
  color: #205be7;
  display: flex;
  flex: none;
  height: 34px;
  justify-content: center;
  width: 34px;
}
.voice-name .avatar-1 { background: #e9f4fa; color: #116b92; }
.voice-name .avatar-2 { background: #f0ebff; color: #6738c4; }
.voice-name .avatar-3 { background: #fff1e5; color: #954b25; }
.voice-name .avatar-4 { background: #fff3db; color: #8a6014; }
.voice-name > span { min-width: 0; }
.voice-name strong, .voice-name small, .reference-file strong {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.voice-name small { color: var(--ink-soft); font-size: 12px; margin-top: 3px; }
.voice-language { color: var(--ink-soft); display: block; margin-top: 2px; }
.voice-badge { align-items: center; border-radius: 6px; display: inline-flex; gap: 5px; padding: 3px 7px; white-space: nowrap; }
.voice-badge::before { background: currentColor; border-radius: 50%; content: ''; height: 5px; width: 5px; }
.voice-badge.green { background: #e4f8f0; color: #087653; }
.voice-badge.orange { background: #fff0df; color: #9b4d00; }
.voice-center :is(.voice-badge, .voice-language, .voice-date, .voice-duration) { font-size: 12px; }
.voice-date, .voice-duration { color: var(--ink-soft); font-variant-numeric: tabular-nums; }
.voice-usage-label { display: none; }
.voice-row-actions { display: flex; gap: 6px; }
.voice-row-actions button { white-space: nowrap; }
.voice-row-actions .danger, .drawer-actions .delete { color: #b8303e; }
.voice-more { position: relative; }
.voice-more-panel {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 8px;
  box-shadow: 0 5px 16px #172b4d24;
  display: grid;
  gap: 3px;
  padding: 4px;
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 2;
}
.voice-more-panel button { border: 0; justify-content: flex-start; white-space: nowrap; }
.voice-table-row:has(+ .voice-pagination) .voice-more-panel { bottom: calc(100% + 6px); top: auto; }
.table-audio { align-items: center; display: flex; gap: 7px; }
.table-audio audio { display: none; }
.row-play, .reference-card :deep(.audio-player-toggle) {
  align-items: center;
  background: white;
  border: 1px solid #d9e4fa;
  border-radius: 50%;
  color: var(--primary);
  display: inline-flex;
  flex: none;
  height: 32px;
  justify-content: center;
  min-height: 32px;
  padding: 0;
  width: 32px;
}
.row-play:hover, .reference-card :deep(.audio-player-toggle:hover) { background: var(--primary-soft); }
.is-playing .row-play, .voice-preview-bar :deep(.audio-player-toggle) { background: var(--primary); color: #fff; }
.voice-preview-bar {
  align-items: center;
  background: #fff;
  border: 1px solid #d8e3fa;
  border-radius: 12px;
  bottom: calc(var(--mobile-nav-height, 0px) + 18px);
  box-shadow: 0 6px 24px #243e6220;
  display: flex;
  gap: 12px;
  padding: 11px 14px;
  position: fixed;
  width: 100cqw;
  z-index: 20;
}
.voice-preview-label { flex: 0 1 260px; min-width: 0; }
.voice-preview-bar :deep(.audio-player) {
  background: transparent;
  border: 0;
  flex: 1;
  grid-template-columns: 38px auto minmax(0, 1fr) auto 34px;
  min-width: 0;
  padding: 0;
}
.voice-preview-bar :deep(.audio-player-toggle) { border-radius: 50%; height: 38px; width: 38px; }
.voice-preview-bar :deep(.audio-player-time) { color: var(--ink-soft); font-size: 12px; }
.voice-preview-bar :deep(.audio-player-progress) { accent-color: var(--primary); min-width: 0; }
.voice-preview-bar :deep(.audio-player-mute) {
  align-items: center;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 7px;
  color: var(--ink-soft);
  display: grid;
  height: 34px;
  padding: 0;
  place-items: center;
}
.voice-preview-bar :deep(.audio-player-mute:hover) { background: var(--primary-soft); }
.voice-table-empty {
  align-items: center;
  color: var(--ink-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
  justify-content: center;
}
.voice-table-empty button { background: none; color: var(--primary); }
.voice-pagination { border-top: 1px solid #edf0f5; padding: 10px 18px; }
.voice-pagination > span { margin-right: auto; }
.voice-pagination > div { align-items: center; display: flex; gap: 6px; }
.voice-overlay {
  background: rgb(28 43 75 / 27%);
  inset: 0 auto 0 0;
  position: fixed;
  width: 100vw;
  z-index: 105;
}
:global(html:has(.voice-center)) { scrollbar-gutter: stable; }
:global(body:has(.voice-overlay)) { overflow: hidden; }
.voice-drawer {
  background: #fff;
  border-left: 1px solid #dfe5ef;
  box-shadow: -10px 0 30px rgb(26 42 70 / 12%);
  display: flex;
  flex-direction: column;
  inset: 0 0 0 auto;
  position: absolute;
  width: min(506px, calc(100% - 12px));
}
.voice-drawer > header {
  align-items: center;
  border-bottom: 1px solid #e7ebf1;
  display: flex;
  justify-content: space-between;
  padding: 18px clamp(14px, 3vw, 26px);
}
.voice-drawer > header h2 { font-size: 22px; margin: 0; }
.drawer-content { flex: 1; overflow: auto; overscroll-behavior: contain; padding-inline: clamp(14px, 3vw, 26px); }
.drawer-section { border-bottom: 1px solid #e8ecf2; padding: 19px 0; }
.drawer-section:last-child { border-bottom: 0; }
.drawer-section h2 { align-items: center; display: flex; font-size: 15px; gap: 5px; margin: 0 0 10px; }
.drawer-section h2 small { color: var(--ink-soft); font-weight: 500; margin-left: auto; }
.drawer-field-row { display: grid; gap: 12px; grid-template-columns: repeat(2, minmax(0, 1fr)); margin-bottom: 10px; }
.drawer-field { display: grid; gap: 6px; min-width: 0; }
.drawer-field > :is(span, label), .field-hint { color: var(--ink-soft); font-size: 13px; }
.drawer-field > :is(span, label), .drawer-section summary { font-weight: 650; }
.required-mark { color: #a33b46; font-size: 12px; }
.drawer-field input, .drawer-field select, .drawer-section textarea { min-width: 0; width: 100%; }
.drawer-field input, .drawer-section textarea { padding-inline: 11px; }
.drawer-section textarea { display: block; min-height: 105px; resize: vertical; }
.reference-card {
  background: #f8faff;
  border: 1px solid #dce7fb;
  border-radius: 9px;
  grid-template-columns: 32px minmax(0, 1fr) auto auto;
  padding: 10px;
}
.reference-file { min-width: 0; }
.reference-file strong { font-size: 13px; }
.reference-file small { color: var(--ink-soft); display: block; margin-top: 2px; }
.reference-card button:not(.audio-player-toggle), .reference-card a { white-space: nowrap; }
.audio-drop {
  align-items: center;
  background: #f7faff;
  border: 1px dashed #9bb5df;
  border-radius: 8px;
  color: #214b87;
  display: flex;
  gap: 10px;
  justify-content: center;
  min-height: 87px;
  padding: 8px 12px;
  text-align: left;
  width: 100%;
}
.audio-drop > * { pointer-events: none; }
.audio-drop > svg { background: #eaf1ff; border-radius: 8px; box-sizing: content-box; flex: none; padding: 8px; }
.audio-drop span { display: grid; gap: 4px; }
.audio-drop:hover, .audio-drop.is-dragging { background: #e9f2ff; border-color: var(--primary); }
.drawer-section summary { cursor: pointer; }
.drawer-section[open] summary { margin-bottom: 10px; }
.speed-control { align-items: center; display: grid; gap: 10px; grid-template-columns: auto minmax(0, 1fr) 44px; }
.speed-control input { width: 100%; }
.project-relation { display: flex; flex-wrap: wrap; gap: 8px 20px; }
.inline-error, .field-hint { margin: 6px 0 0; }
.inline-error { color: #b8303e; font-size: 13px; }
.voice-drawer > footer { border-top: 1px solid #e3e8ef; padding: 14px clamp(14px, 3vw, 26px); }
.voice-drawer > footer p { margin: 0 0 8px; }
.drawer-actions { gap: 6px; justify-content: flex-end; }
.drawer-actions .delete { margin-right: auto; }
.drawer-actions .save { border-color: var(--primary); min-width: 80px; }
.drawer-actions .save:disabled { background: #e2e9f8; border-color: #e2e9f8; color: #586d93; opacity: 1; }
.drawer-enter-active, .drawer-leave-active { transition: opacity .18s ease; }
.drawer-enter-active .voice-drawer, .drawer-leave-active .voice-drawer { transition: transform .18s ease; }
.drawer-enter-from, .drawer-leave-to { opacity: 0; }
.drawer-enter-from .voice-drawer, .drawer-leave-to .voice-drawer { transform: translateX(100%); }
.spin { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@container (max-width: 760px) {
  .voice-table-head { display: none; }
  .voice-table-row { grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 12px; }
  .voice-table-row .voice-name { grid-column: 1 / -1; }
  .voice-usage-label { color: var(--ink-soft); display: block; }
}
@container (max-width: 720px) {
  .voice-search { flex-basis: 100%; max-width: none; }
  .voice-filters { flex: 1 1 290px; }
  .voice-toolbar select { flex: 1 1 auto; }
}
@container (max-width: 550px) {
  .voice-quick-filters { gap: 0 14px; padding-inline: 12px; }
  .voice-quick-filters button { min-height: 40px; }
  .voice-preview-bar { display: grid; gap: 6px; grid-template-columns: minmax(0, 1fr) 34px; }
  .voice-preview-bar :deep(.audio-player) { grid-column: 1 / -1; grid-row: 2; }
  .preview-close { grid-column: 2; grid-row: 1; }
}
@media (prefers-reduced-motion: reduce) {
  .drawer-enter-active, .drawer-leave-active,
  .drawer-enter-active .voice-drawer, .drawer-leave-active .voice-drawer { transition: none; }
}
</style>
