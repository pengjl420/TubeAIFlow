<script setup lang="ts">
import { onBeforeRouteLeave } from 'vue-router'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  Copy,
  Download,
  Ellipsis,
  Mic2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  SkipBack,
  SkipForward,
  Tag,
  Trash2,
  Upload,
  X,
} from 'lucide-vue-next'

import { API_BASE_URL, withApiAuthUrl } from '../../api/client'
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
import ListEmpty from '../../components/common/ListEmpty.vue'
import ListPagination from '../../components/common/ListPagination.vue'
import ListStatusTabs from '../../components/common/ListStatusTabs.vue'
import SearchField from '../../components/common/SearchField.vue'
import { confirmAction, feedbackState, showToast, usePageFeedback } from '../../services/feedback'
import { formatDuration } from '../../utils/time'
import { DEFAULT_ENGINE_BY_LANGUAGE, TTS_ENGINE_LABELS } from '../../utils/tts'

type LanguageTab = 'all' | VoiceLanguage
type ReferenceTextFilter = '' | 'ready' | 'missing'
type SortOption = 'updated_desc' | 'usage_desc' | 'name_asc'

const LANGUAGE_TAB_LABELS: Record<LanguageTab, string> = {
  all: '全部音色',
  'zh-CN': '中文',
  'en-US': '英文',
  'yue-HK': '粤语',
}

const LANGUAGE_OPTIONS: Array<{ value: VoiceLanguage; label: string }> = [
  { value: 'zh-CN', label: '中文' },
  { value: 'en-US', label: '英文' },
  { value: 'yue-HK', label: '粤语' },
]

const MAX_TAGS = 10
const MAX_TAG_LENGTH = 24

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

// Form state
const name = ref('')
const ttsEngine = ref<VoiceTtsEngine>('index_tts')
const language = ref<VoiceLanguage>('zh-CN')
const referenceAudioText = ref('')
const cosyvoiceSpeed = ref(1)
const qwenSpeed = ref(1)
const tags = ref<string[]>([])
const tagInput = ref('')
const tagError = ref('')
const audioFile = ref<File | null>(null)
const audioInput = ref<HTMLInputElement | null>(null)
const audioError = ref('')
const draggingAudio = ref(false)
const saveError = ref('')

// Page state
const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const error = ref('')
const message = ref('')
usePageFeedback(error, message, { errorTitle: '音色操作失败', messageTitle: '音色状态' })

// Filters & sorting
const search = ref('')
const searchInput = ref<InstanceType<typeof SearchField> | null>(null)
const languageTab = ref<LanguageTab>('all')
const engineFilter = ref<VoiceTtsEngine | ''>('')
const referenceTextFilter = ref<ReferenceTextFilter>('')
const tagFilter = ref('')
const sortBy = ref<SortOption>('updated_desc')
const page = ref(1)
const pageSize = ref(10)
const listViewport = ref<HTMLElement>()

const hasFilters = computed(() =>
  Boolean(
    search.value.trim()
    || engineFilter.value
    || referenceTextFilter.value
    || tagFilter.value
    || languageTab.value !== 'all',
  ),
)

watch([search, languageTab, engineFilter, referenceTextFilter, tagFilter, sortBy, pageSize], () => {
  page.value = 1
})

// Row floating actions menu (Teleported to body to prevent clipping)
const openActionsVoiceId = ref('')
const actionMenuPos = ref({ top: 0, right: 16, openUpward: false })
const actionMenuPanel = ref<HTMLElement | null>(null)
let actionMenuTrigger: HTMLElement | null = null
const openActionsVoice = computed(() => voices.value.find(v => v.id === openActionsVoiceId.value) || null)

// Preview dock state
const activePreviewId = ref('')
const activePreview = computed(() => voices.value.find(voice => voice.id === activePreviewId.value) || null)
const listPlayer = ref<InstanceType<typeof AudioPlayer> | null>(null)
const listPlaying = ref(false)
const listMuted = ref(false)
const durations = ref<Record<string, number>>({})
watch(() => activePreview.value?.updated_at, () => { listPlaying.value = false }, { flush: 'sync' })
watch(drawerOpen, (open) => {
  if (open) {
    listPlayer.value?.pause()
    closeRowActions()
  }
})

// Derived collections
const selectedVoice = computed(() => voices.value.find(item => item.id === selectedVoiceId.value) || null)

const languageCounts = computed<Record<LanguageTab, number>>(() => {
  const counts: Record<LanguageTab, number> = {
    all: voices.value.length,
    'zh-CN': 0,
    'en-US': 0,
    'yue-HK': 0,
  }
  for (const voice of voices.value) {
    const lang = voice.language || 'zh-CN'
    if (lang in counts) counts[lang] += 1
  }
  return counts
})

const allTagsWithCount = computed(() => {
  const freq = new Map<string, number>()
  for (const voice of voices.value) {
    for (const tag of voice.tags || []) {
      const clean = tag.trim()
      if (clean) freq.set(clean, (freq.get(clean) || 0) + 1)
    }
  }
  return Array.from(freq.entries())
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN'))
    .map(([label, count]) => ({ label, count }))
})

const suggestedTags = computed(() => {
  const existing = new Set(tags.value)
  return allTagsWithCount.value
    .map(item => item.label)
    .filter(label => !existing.has(label))
    .slice(0, 8)
})

const filteredVoices = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  const filtered = voices.value.filter((voice) => {
    const voiceLang = voice.language || 'zh-CN'
    if (languageTab.value !== 'all' && voiceLang !== languageTab.value) return false
    if (engineFilter.value && voice.tts_engine !== engineFilter.value) return false
    const hasText = Boolean(voice.reference_audio_text.trim())
    if (referenceTextFilter.value === 'ready' && !hasText) return false
    if (referenceTextFilter.value === 'missing' && hasText) return false
    if (tagFilter.value && !(voice.tags || []).includes(tagFilter.value)) return false
    if (!keyword) return true
    return [
      voice.name,
      voice.original_filename,
      engineLabel(voice.tts_engine),
      voice.reference_audio_text,
      ...(voice.tags || []),
    ].some(value => (value || '').toLowerCase().includes(keyword))
  })

  return filtered.sort((a, b) => {
    if (sortBy.value === 'usage_desc') {
      const diff = (b.usage_count || 0) - (a.usage_count || 0)
      if (diff !== 0) return diff
    } else if (sortBy.value === 'name_asc') {
      return a.name.localeCompare(b.name, 'zh-CN')
    }
    return new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime()
  })
})

const totalPages = computed(() => Math.max(1, Math.ceil(filteredVoices.value.length / pageSize.value)))
watch([search, languageTab, engineFilter, referenceTextFilter, tagFilter, sortBy, pageSize, page], () => {
  listViewport.value?.scrollTo(0, 0)
  closeRowActions()
}, { flush: 'post' })
watch(totalPages, (total) => { page.value = Math.min(page.value, total) })

const pagedVoices = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filteredVoices.value.slice(start, start + pageSize.value)
})

// Preview dock playlist navigation (based on current filtered list)
const previewIndex = computed(() =>
  activePreviewId.value ? filteredVoices.value.findIndex(v => v.id === activePreviewId.value) : -1,
)
const canPreviewPrev = computed(() => previewIndex.value > 0)
const canPreviewNext = computed(() => previewIndex.value >= 0 && previewIndex.value < filteredVoices.value.length - 1)

// Drawer draft tracking
const savedDraft = ref('')
const drawerHeading = ref<HTMLElement>()
let drawerTrigger: HTMLElement | null = null
const draftSnapshot = computed(() => JSON.stringify([
  name.value,
  ttsEngine.value,
  language.value,
  referenceAudioText.value,
  cosyvoiceSpeed.value,
  qwenSpeed.value,
  tags.value,
]))
const dirty = computed(() => drawerOpen.value && (draftSnapshot.value !== savedDraft.value || Boolean(audioFile.value)))
const drawerTitle = computed(() => selectedVoice.value ? '音色编辑' : '新建音色')
const referenceTextRequired = computed(() => ttsEngine.value === 'cosyvoice')
const saveRequirement = computed(() => {
  if (!name.value.trim()) return '请输入音色名称'
  if (!selectedVoice.value && !audioFile.value) return '请选择参考音频'
  if (referenceTextRequired.value && !referenceAudioText.value.trim()) return 'CosyVoice 需填写参考音频逐字稿'
  return ''
})
const storedEngine = computed(() => {
  const voice = selectedVoice.value
  if (voice && (voice.language || 'zh-CN') === language.value
      && voice.tts_engine !== DEFAULT_ENGINE_BY_LANGUAGE[language.value] && voice.tts_engine !== 'qwen3_tts') {
    return voice.tts_engine
  }
  return undefined
})
const previewUrl = computed(() => {
  if (audioFile.value) return URL.createObjectURL(audioFile.value)
  return selectedVoice.value ? audioUrl(selectedVoice.value) : ''
})

function engineLabel(engine: VoiceTtsEngine) {
  return TTS_ENGINE_LABELS[engine] || engine
}

function engineTone(engine: VoiceTtsEngine) {
  switch (engine) {
    case 'qwen3_tts': return 'cloud'
    case 'moss_tts': return 'violet'
    case 'cosyvoice': return 'teal'
    default: return 'slate'
  }
}

function languageLabel(value: VoiceLanguage) {
  return value === 'en-US' ? '英文' : value === 'yue-HK' ? '粤语' : '中文'
}

function languageAvatarClass(value: VoiceLanguage) {
  if (value === 'en-US') return 'avatar-en'
  if (value === 'yue-HK') return 'avatar-yue'
  return 'avatar-zh'
}

function speedSummary(voice: VoiceProfile) {
  if (voice.tts_engine === 'qwen3_tts' && voice.language === 'en-US') {
    return `云端 ${(voice.qwen_speed ?? 1).toFixed(2)}×`
  }
  if (voice.tts_engine === 'cosyvoice' && Math.abs((voice.cosyvoice_speed ?? 1) - 1) > 0.001) {
    return `${voice.cosyvoice_speed.toFixed(2)}×`
  }
  return ''
}

function selectLanguage(nextLang: VoiceLanguage) {
  language.value = nextLang
  if (ttsEngine.value !== 'qwen3_tts') {
    ttsEngine.value = DEFAULT_ENGINE_BY_LANGUAGE[nextLang]
  }
}

watch(previewUrl, (url, previous) => {
  if (url !== previous && previous.startsWith('blob:')) URL.revokeObjectURL(previous)
}, { flush: 'post' })

function audioUrl(voice: VoiceProfile) {
  return withApiAuthUrl(`${API_BASE_URL}/voices/${encodeURIComponent(voice.id)}/audio?v=${encodeURIComponent(voice.updated_at)}`)
}

function formatDate(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' })
}

// Tag operations
function addTag(raw?: string) {
  tagError.value = ''
  const value = (raw ?? tagInput.value).trim()
  if (!value) {
    tagInput.value = ''
    return
  }
  if (value.length > MAX_TAG_LENGTH) {
    tagError.value = `单个标签不超过 ${MAX_TAG_LENGTH} 个字符`
    return
  }
  if (tags.value.includes(value)) {
    tagInput.value = ''
    return
  }
  if (tags.value.length >= MAX_TAGS) {
    tagError.value = `最多添加 ${MAX_TAGS} 个标签`
    return
  }
  tags.value = [...tags.value, value]
  if (raw === undefined) tagInput.value = ''
}

function removeTag(target: string) {
  tagError.value = ''
  tags.value = tags.value.filter(t => t !== target)
}

function handleTagKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' || event.key === ',' || event.key === '，') {
    event.preventDefault()
    addTag()
  } else if (event.key === 'Backspace' && !tagInput.value && tags.value.length) {
    tags.value = tags.value.slice(0, -1)
  }
}

function filterByTag(tag: string) {
  tagFilter.value = tagFilter.value === tag ? '' : tag
}

// Audio preview dock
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

async function stepPreview(delta: -1 | 1) {
  const nextIdx = previewIndex.value + delta
  const target = filteredVoices.value[nextIdx]
  if (!target) return
  await togglePreview(target)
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

// Floating row action menu
function toggleRowActions(voice: VoiceProfile, event: MouseEvent) {
  const trigger = event.currentTarget as HTMLButtonElement
  if (openActionsVoiceId.value === voice.id) {
    closeRowActions()
    return
  }
  actionMenuTrigger = trigger
  const rect = trigger.getBoundingClientRect()
  const menuHeight = 140
  const spaceBelow = window.innerHeight - rect.bottom
  const openUpward = spaceBelow < menuHeight && rect.top > menuHeight
  const right = Math.max(12, window.innerWidth - rect.right)
  actionMenuPos.value = {
    top: openUpward ? rect.top - 6 : rect.bottom + 6,
    right,
    openUpward,
  }
  openActionsVoiceId.value = voice.id
  void nextTick(() => {
    actionMenuPanel.value?.querySelector<HTMLElement>('button, a')?.focus()
  })
}

function closeRowActions(restoreFocus = false) {
  if (!openActionsVoiceId.value) return
  openActionsVoiceId.value = ''
  if (restoreFocus && actionMenuTrigger?.isConnected) {
    actionMenuTrigger.focus()
  }
  actionMenuTrigger = null
}

function handleGlobalPointerDown(event: PointerEvent) {
  if (!openActionsVoiceId.value) return
  const target = event.target as Node | null
  if (
    target
    && (actionMenuPanel.value?.contains(target) || actionMenuTrigger?.contains(target))
  ) {
    return
  }
  closeRowActions()
}

function handleGlobalKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && openActionsVoiceId.value) {
    event.stopPropagation()
    closeRowActions(true)
    return
  }
  if (
    event.key === ' '
    && activePreview.value
    && !drawerOpen.value
    && !openActionsVoiceId.value
    && !feedbackState.confirm
  ) {
    const active = document.activeElement
    if (!active || active === document.body || active === listViewport.value) {
      event.preventDefault()
      void listPlayer.value?.togglePlayback()
    }
  }
}

function handleViewportChange() {
  if (openActionsVoiceId.value) closeRowActions()
}

// Data loading & CRUD
async function load() {
  loading.value = true
  loadError.value = ''
  try {
    voices.value = await listVoices()
    if (tagFilter.value && !allTagsWithCount.value.some(t => t.label === tagFilter.value)) {
      tagFilter.value = ''
    }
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
  tagError.value = ''
  tagInput.value = ''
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
  qwenSpeed.value = voice.qwen_speed ?? 1
  tags.value = [...(voice.tags || [])]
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
  language.value = languageTab.value !== 'all' ? languageTab.value : 'zh-CN'
  ttsEngine.value = DEFAULT_ENGINE_BY_LANGUAGE[language.value]
  referenceAudioText.value = ''
  cosyvoiceSpeed.value = 1
  qwenSpeed.value = 1
  tags.value = tagFilter.value ? [tagFilter.value] : []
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
  if (tagInput.value.trim()) addTag()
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
      qwen_speed: qwenSpeed.value,
      tags: tags.value,
      file: audioFile.value,
    }
    const isEdit = Boolean(selectedVoiceId.value)
    const saved = isEdit
      ? await updateVoice(selectedVoiceId.value, input)
      : await createVoice(input)
    const merged: VoiceProfile = isEdit
      ? {
          ...saved,
          usage_count: selectedVoice.value?.usage_count ?? saved.usage_count ?? 0,
          running_plan_count: selectedVoice.value?.running_plan_count ?? saved.running_plan_count ?? 0,
        }
      : { ...saved, usage_count: saved.usage_count ?? 0, running_plan_count: saved.running_plan_count ?? 0 }

    voices.value = isEdit
      ? voices.value.map(voice => voice.id === merged.id ? merged : voice)
      : [merged, ...voices.value]
    openEditor(merged)
    showToast({
      title: isEdit ? '保存成功' : '音色已创建',
      description: `“${merged.name}”的配置已${isEdit ? '更新' : '保存'}。`,
      tone: 'success',
    })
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
    openEditor(voices.value.find(item => item.id === duplicated.id) || duplicated, trigger)
    showToast({ title: '音色已复制', description: `已创建“${duplicated.name}”。`, tone: 'success' })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '复制音色失败'
    showToast({ title: '复制失败', description: error.value, tone: 'danger' })
  } finally {
    saving.value = false
  }
}

function runFloatingAction(action: 'duplicate' | 'delete') {
  const voice = openActionsVoice.value
  const trigger = actionMenuTrigger
  closeRowActions()
  if (!voice) return
  if (action === 'duplicate') void duplicateVoice(voice, trigger ?? undefined)
  else void remove(voice)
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
  languageTab.value = 'all'
  engineFilter.value = ''
  referenceTextFilter.value = ''
  tagFilter.value = ''
  page.value = 1
}

onBeforeRouteLeave(canDiscard)
onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  window.addEventListener('pointerdown', handleGlobalPointerDown, true)
  window.addEventListener('keydown', handleGlobalKeydown)
  window.addEventListener('resize', handleViewportChange)
  void load()
})
onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', beforeUnload)
  window.removeEventListener('pointerdown', handleGlobalPointerDown, true)
  window.removeEventListener('keydown', handleGlobalKeydown)
  window.removeEventListener('resize', handleViewportChange)
  if (previewUrl.value.startsWith('blob:')) URL.revokeObjectURL(previewUrl.value)
})
</script>

<template>
  <section class="voice-center taf-list-view">
    <header class="taf-view-heading taf-compact-heading">
      <h1>音色中心</h1>
      <ListStatusTabs
        v-if="voices.length"
        v-model="languageTab"
        :labels="LANGUAGE_TAB_LABELS"
        :counts="languageCounts"
        label="按语言筛选音色"
        panel-id="voice-list-panel"
      />
      <div class="voice-toolbar taf-toolbar taf-header-toolbar">
        <template v-if="voices.length">
          <SearchField
            ref="searchInput"
            v-model="search"
            label="搜索音色"
            placeholder="搜索名称、文件、标签或参考文本"
          />
          <div class="voice-filters">
            <select v-model="engineFilter" :class="{ 'is-filtered': engineFilter }" aria-label="配音引擎筛选">
              <option value="">全部引擎</option>
              <option value="index_tts">IndexTTS</option>
              <option value="moss_tts">MOSS-TTS</option>
              <option value="cosyvoice">CosyVoice</option>
              <option value="qwen3_tts">Qwen3-TTS（云端）</option>
            </select>
            <select v-model="referenceTextFilter" :class="{ 'is-filtered': referenceTextFilter }" aria-label="参考文本状态筛选">
              <option value="">全部文本</option>
              <option value="ready">有参考文本</option>
              <option value="missing">缺少参考文本</option>
            </select>
            <select
              v-if="allTagsWithCount.length"
              v-model="tagFilter"
              :class="{ 'is-filtered': tagFilter }"
              aria-label="标签筛选"
            >
              <option value="">全部标签</option>
              <option v-for="item in allTagsWithCount" :key="item.label" :value="item.label">
                #{{ item.label }} ({{ item.count }})
              </option>
            </select>
            <select v-model="sortBy" aria-label="排序方式">
              <option value="updated_desc">最近更新</option>
              <option value="usage_desc">最常使用</option>
              <option value="name_asc">按名称</option>
            </select>
          </div>
          <div class="voice-toolbar-actions">
            <button v-if="hasFilters" class="clear-filters" type="button" @click="resetFilters">重置</button>
            <button
              class="voice-refresh icon-only"
              aria-label="刷新音色"
              title="刷新音色列表"
              type="button"
              :disabled="loading || saving"
              @click="load()"
            >
              <RefreshCw :size="16" :class="{ spin: loading }" />
            </button>
          </div>
        </template>
        <button class="voice-primary" type="button" @click="openCreate"><Plus :size="17" /> 新建音色</button>
      </div>
    </header>

    <div
      id="voice-list-panel"
      ref="listViewport"
      class="taf-list-scroll"
      tabindex="0"
      role="region"
      aria-label="音色列表"
      @scroll="handleViewportChange"
    >
      <div v-if="loadError" class="taf-state">
        <p role="alert">{{ loadError }}</p>
        <button type="button" :disabled="loading" @click="load">重新加载</button>
      </div>
      <ListEmpty
        v-if="!loading && !voices.length && !loadError"
        :icon="Mic2"
        title="尚未创建音色"
        action="新建第一个音色"
        @action="openCreate"
      >
        选择语言和配音引擎，添加参考音频。保存后即可在配音计划中使用。
      </ListEmpty>

      <div v-if="loading || voices.length" class="voice-table-card">
        <div v-if="pagedVoices.length" class="voice-table-head">
          <span>音色 / 标签</span>
          <span>引擎 / 语言</span>
          <span>参考文本</span>
          <span>关联计划</span>
          <span>试听</span>
          <span class="head-actions">操作</span>
        </div>

        <div v-if="loading && !voices.length" class="voice-table-empty" role="status">
          <RefreshCw class="spin" :size="22" /> 正在加载音色…
        </div>

        <div v-else-if="!pagedVoices.length" class="voice-table-empty">
          <Mic2 :size="25" />
          <strong>没有匹配的音色</strong>
          <small>尝试调整搜索词或筛选条件</small>
          <button type="button" @click="resetFilters">清除筛选</button>
        </div>

        <article
          v-for="voice in pagedVoices"
          v-else
          :key="voice.id"
          class="voice-table-row"
          :class="{ 'is-playing': voice.id === activePreviewId && listPlaying, 'is-active-preview': voice.id === activePreviewId }"
        >
          <div class="voice-identity">
            <button
              class="voice-name"
              type="button"
              :aria-label="`编辑音色 ${voice.name}`"
              @click="editVoice(voice, $event)"
            >
              <i :class="languageAvatarClass(voice.language || 'zh-CN')">
                <Mic2 :size="16" />
              </i>
              <span class="voice-name-text">
                <strong :title="voice.name">{{ voice.name }}</strong>
                <small :title="`${voice.original_filename} · 更新于 ${formatDate(voice.updated_at)}`">
                  {{ voice.original_filename }}
                </small>
              </span>
            </button>
            <div v-if="voice.tags?.length" class="voice-row-tags" aria-label="音色标签">
              <button
                v-for="tag in voice.tags.slice(0, 3)"
                :key="tag"
                type="button"
                class="voice-tag-chip"
                :class="{ 'is-active': tagFilter === tag }"
                :title="`按标签“${tag}”筛选`"
                @click="filterByTag(tag)"
              >
                {{ tag }}
              </button>
              <span
                v-if="voice.tags.length > 3"
                class="voice-tag-more"
                :title="voice.tags.slice(3).join('、')"
              >
                +{{ voice.tags.length - 3 }}
              </span>
            </div>
          </div>

          <div class="voice-engine-cell">
            <span class="engine-pill" :data-tone="engineTone(voice.tts_engine)">
              {{ engineLabel(voice.tts_engine) }}
              <em v-if="voice.tts_engine === 'qwen3_tts'">云端</em>
            </span>
            <small class="voice-language">
              {{ languageLabel(voice.language || 'zh-CN') }}
              <template v-if="speedSummary(voice)"> · {{ speedSummary(voice) }}</template>
            </small>
          </div>

          <div class="voice-ref-cell">
            <template v-if="voice.reference_audio_text.trim()">
              <p class="voice-ref-preview" :title="voice.reference_audio_text">
                {{ voice.reference_audio_text }}
              </p>
            </template>
            <template v-else-if="voice.tts_engine === 'cosyvoice'">
              <span class="voice-badge orange">需补充逐字稿</span>
            </template>
            <template v-else>
              <span class="voice-ref-optional">未填写（选填）</span>
            </template>
          </div>

          <div class="voice-usage">
            <span class="voice-usage-label">关联计划</span>
            <span class="usage-count" :class="{ 'is-zero': !voice.usage_count }">
              {{ voice.usage_count ? `${voice.usage_count} 个` : '未使用' }}
            </span>
            <span v-if="voice.running_plan_count" class="running-badge">
              {{ voice.running_plan_count }} 生成中
            </span>
          </div>

          <div class="table-audio">
            <audio
              :key="audioUrl(voice)"
              :src="audioUrl(voice)"
              preload="metadata"
              @loadedmetadata="durations[audioUrl(voice)] = ($event.target as HTMLAudioElement).duration"
            ></audio>
            <button
              :id="`voice-preview-${voice.id}`"
              class="row-play"
              type="button"
              :aria-label="`${voice.id === activePreviewId && listPlaying ? '暂停' : '试听'} ${voice.name}`"
              @click="togglePreview(voice)"
            >
              <Pause v-if="voice.id === activePreviewId && listPlaying" :size="14" fill="currentColor" />
              <Play v-else :size="14" fill="currentColor" />
            </button>
            <span class="voice-duration">{{ formatDuration(durations[audioUrl(voice)], '—') }}</span>
          </div>

          <div class="voice-row-actions">
            <button type="button" @click="editVoice(voice, $event)">编辑</button>
            <button
              type="button"
              class="more-trigger"
              :aria-label="`更多操作 ${voice.name}`"
              :aria-expanded="openActionsVoiceId === voice.id"
              aria-haspopup="menu"
              @click="toggleRowActions(voice, $event)"
            >
              <Ellipsis :size="16" />
            </button>
          </div>
        </article>
      </div>
    </div>

    <Transition name="preview-dock">
      <div v-if="activePreview" class="voice-preview-bar" role="region" aria-label="参考音频播放器">
        <div class="preview-nav">
          <button
            class="icon-button"
            type="button"
            aria-label="试听上一条音色"
            title="上一条"
            :disabled="!canPreviewPrev"
            @click="stepPreview(-1)"
          >
            <SkipBack :size="15" />
          </button>
          <button
            class="icon-button"
            type="button"
            aria-label="试听下一条音色"
            title="下一条"
            :disabled="!canPreviewNext"
            @click="stepPreview(1)"
          >
            <SkipForward :size="15" />
          </button>
        </div>

        <div class="voice-preview-label voice-name">
          <i :class="languageAvatarClass(activePreview.language || 'zh-CN')">
            <Mic2 :size="15" />
          </i>
          <span class="voice-name-text">
            <strong :title="activePreview.name">{{ activePreview.name }}</strong>
            <small>
              {{ engineLabel(activePreview.tts_engine) }} · {{ languageLabel(activePreview.language || 'zh-CN') }}
              <template v-if="previewIndex >= 0"> · {{ previewIndex + 1 }}/{{ filteredVoices.length }}</template>
            </small>
          </span>
        </div>

        <AudioPlayer
          ref="listPlayer"
          :key="audioUrl(activePreview)"
          v-model:muted="listMuted"
          :src="audioUrl(activePreview)"
          volume-control
          @playing-change="listPlaying = $event"
          @playback-error="reportPlaybackError"
        />

        <button class="icon-button preview-close" type="button" aria-label="关闭试听" title="关闭试听" @click="dismissPreview">
          <X :size="16" />
        </button>
      </div>
    </Transition>

    <ListPagination
      v-if="filteredVoices.length"
      v-model:page="page"
      v-model:page-size="pageSize"
      :pages="totalPages"
      :total="filteredVoices.length"
    />
  </section>

  <!-- Teleported floating row actions menu -->
  <Teleport to="body">
    <div
      v-if="openActionsVoice"
      ref="actionMenuPanel"
      class="voice-more-panel"
      :class="{ 'is-upward': actionMenuPos.openUpward }"
      :style="{
        top: `${actionMenuPos.top}px`,
        right: `${actionMenuPos.right}px`,
      }"
      role="menu"
      aria-label="音色更多操作"
    >
      <button type="button" role="menuitem" @click="runFloatingAction('duplicate')">
        <Copy :size="14" /> 复制音色
      </button>
      <a
        role="menuitem"
        :href="audioUrl(openActionsVoice)"
        :download="openActionsVoice.original_filename"
        @click="closeRowActions()"
      >
        <Download :size="14" /> 下载原音频
      </a>
      <hr class="menu-divider" />
      <button class="danger" type="button" role="menuitem" @click="runFloatingAction('delete')">
        <Trash2 :size="14" /> 删除音色
      </button>
    </div>
  </Teleport>

  <!-- Create / Edit Drawer -->
  <Teleport to="body">
    <Transition name="drawer">
      <div v-if="drawerOpen" class="voice-overlay" @mousedown.self.prevent @click.self="requestClose">
        <aside
          class="voice-drawer"
          role="dialog"
          aria-modal="true"
          aria-labelledby="voice-drawer-heading"
          :inert="saving"
          @keydown="handleDrawerKeydown"
        >
          <header class="taf-drawer-header">
            <div class="drawer-title-group">
              <h2 id="voice-drawer-heading" ref="drawerHeading" tabindex="-1">{{ drawerTitle }}</h2>
              <p v-if="selectedVoice" class="drawer-meta">
                <span>更新于 {{ formatDate(selectedVoice.updated_at) }}</span>
                <span>·</span>
                <span>关联 {{ selectedVoice.usage_count || 0 }} 个计划</span>
                <span v-if="selectedVoice.running_plan_count" class="meta-running">
                  · {{ selectedVoice.running_plan_count }} 个生成中
                </span>
              </p>
            </div>
            <button type="button" aria-label="关闭音色编辑" @click="requestClose"><X :size="18" /></button>
          </header>

          <div class="drawer-content">
            <section class="drawer-section">
              <h2>基本信息</h2>
              <label class="drawer-field">
                <span>音色名称 <b class="required-mark" aria-hidden="true">*</b></span>
                <input v-model="name" required maxlength="120" placeholder="例如：纪录片女声、哲学解说男声" />
              </label>

              <div class="drawer-field">
                <span>语言</span>
                <div class="language-segmented" role="radiogroup" aria-label="选择音色语言">
                  <button
                    v-for="opt in LANGUAGE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    role="radio"
                    :aria-checked="language === opt.value"
                    :class="{ 'is-selected': language === opt.value }"
                    @click="selectLanguage(opt.value)"
                  >
                    {{ opt.label }}
                  </button>
                </div>
              </div>

              <div class="drawer-field">
                <label for="voice-engine">配音引擎</label>
                <select id="voice-engine" v-model="ttsEngine">
                  <option :value="DEFAULT_ENGINE_BY_LANGUAGE[language]">
                    {{ engineLabel(DEFAULT_ENGINE_BY_LANGUAGE[language]) }}（推荐 · 本地）
                  </option>
                  <option value="qwen3_tts">Qwen3-TTS（云端兼容）</option>
                  <option v-if="storedEngine" :value="storedEngine">
                    {{ engineLabel(storedEngine) }}（已保存）
                  </option>
                </select>
              </div>

              <div class="drawer-field">
                <label for="voice-tag-input">
                  音色标签
                  <small class="field-inline-count">{{ tags.length }}/{{ MAX_TAGS }}</small>
                </label>
                <div class="tag-editor" @click="($event.currentTarget as HTMLElement).querySelector('input')?.focus()">
                  <span v-for="tag in tags" :key="tag" class="editor-tag-chip">
                    <Tag :size="11" />
                    {{ tag }}
                    <button type="button" :aria-label="`移除标签 ${tag}`" @click.stop="removeTag(tag)">
                      <X :size="12" />
                    </button>
                  </span>
                  <input
                    id="voice-tag-input"
                    v-model="tagInput"
                    type="text"
                    :maxlength="MAX_TAG_LENGTH"
                    :placeholder="tags.length ? '继续输入，回车添加…' : '输入标签后按回车（如：男声、哲学、纪录片）'"
                    @keydown="handleTagKeydown"
                    @blur="addTag()"
                  />
                </div>
                <p v-if="tagError" class="inline-error" role="alert">{{ tagError }}</p>
                <div v-if="suggestedTags.length" class="tag-suggestions">
                  <span class="suggestion-label">常用标签：</span>
                  <button
                    v-for="item in suggestedTags"
                    :key="item"
                    type="button"
                    class="suggestion-chip"
                    @click="addTag(item)"
                  >
                    + {{ item }}
                  </button>
                </div>
              </div>
            </section>

            <section class="drawer-section">
              <h2>
                参考音频
                <b v-if="!selectedVoice" class="required-mark" aria-hidden="true">*</b>
                <small>支持拖拽音频直接{{ previewUrl ? '替换' : '上传' }}</small>
              </h2>
              <div
                class="audio-drop-wrapper"
                :class="{ 'is-dragging': draggingAudio }"
                @dragover.prevent="draggingAudio = true"
                @dragleave.self="draggingAudio = false"
                @drop.prevent="dropAudio"
              >
                <AudioPlayer
                  v-if="previewUrl"
                  :key="previewUrl"
                  class="reference-card"
                  :src="previewUrl"
                  compact
                  @playback-error="reportPlaybackError"
                >
                  <template #default="{ duration }">
                    <div class="reference-file">
                      <strong :title="audioFile?.name || selectedVoice?.original_filename">
                        {{ audioFile?.name || selectedVoice?.original_filename }}
                      </strong>
                      <small>
                        {{ duration }}
                        <template v-if="audioFile"> · 待保存的新音频</template>
                      </small>
                    </div>
                    <button type="button" aria-label="替换参考音频" @click="audioInput?.click()">替换</button>
                    <button
                      v-if="audioFile"
                      type="button"
                      aria-label="撤销选择"
                      title="撤销选择"
                      @click="clearAudio"
                    >
                      <X :size="15" />
                    </button>
                    <a
                      v-else-if="selectedVoice"
                      :href="audioUrl(selectedVoice)"
                      :download="selectedVoice.original_filename"
                      aria-label="下载原文件"
                      title="下载原文件"
                    >
                      <Download :size="14" />
                    </a>
                  </template>
                </AudioPlayer>
                <button
                  v-else
                  class="audio-drop"
                  type="button"
                  @click="audioInput?.click()"
                >
                  <Upload :size="18" />
                  <span>
                    <strong>选择文件或拖入参考音频</strong>
                    <small>WAV / MP3 / FLAC / M4A，最大 100 MB</small>
                  </span>
                </button>
                <div v-if="draggingAudio && previewUrl" class="drag-replace-overlay">
                  松开鼠标替换参考音频
                </div>
              </div>
              <input
                ref="audioInput"
                hidden
                type="file"
                accept=".wav,.mp3,.flac,.m4a"
                aria-label="选择参考音频文件"
                @change="selectAudio"
              />
              <p v-if="audioError" class="inline-error" role="alert">{{ audioError }}</p>
            </section>

            <section class="drawer-section">
              <h2>
                <label for="voice-reference-text">参考文本</label>
                <b v-if="referenceTextRequired" class="required-mark" aria-hidden="true">*</b>
                <small>{{ referenceTextRequired ? '必填 · ' : '选填 · ' }}{{ referenceAudioText.length }} 字符</small>
              </h2>
              <textarea
                id="voice-reference-text"
                v-model="referenceAudioText"
                :required="referenceTextRequired"
                rows="4"
                placeholder="填写参考音频中实际说出的文字，便于复查与部分引擎精准克隆"
              ></textarea>
              <p v-if="referenceTextRequired" class="field-hint">CosyVoice 需要填写参考音频的逐字稿。</p>
            </section>

            <section v-if="ttsEngine === 'qwen3_tts' && language === 'en-US'" class="drawer-section">
              <h2>引擎参数</h2>
              <label class="speed-control">
                <span>云端语速</span>
                <input v-model.number="qwenSpeed" type="range" min="0.7" max="1.3" step="0.05" />
                <b>{{ qwenSpeed.toFixed(2) }}×</b>
                <button
                  v-if="Math.abs(qwenSpeed - 1) > 0.001"
                  type="button"
                  class="speed-reset"
                  title="恢复原速 1.00×"
                  @click.prevent="qwenSpeed = 1"
                >
                  <RotateCcw :size="13" />
                </button>
              </label>
              <p class="field-hint">0.70× 至 1.30×，原速为 1.00×。仅影响新建的云端配音任务，参考音频保持原速。</p>
            </section>

            <section v-if="referenceTextRequired" class="drawer-section">
              <h2>引擎参数</h2>
              <label class="speed-control">
                <span>CosyVoice 语速</span>
                <input v-model.number="cosyvoiceSpeed" type="range" min="0.5" max="2" step="0.05" />
                <b>{{ cosyvoiceSpeed.toFixed(2) }}×</b>
                <button
                  v-if="Math.abs(cosyvoiceSpeed - 1) > 0.001"
                  type="button"
                  class="speed-reset"
                  title="恢复原速 1.00×"
                  @click.prevent="cosyvoiceSpeed = 1"
                >
                  <RotateCcw :size="13" />
                </button>
              </label>
            </section>
          </div>

          <footer>
            <p v-if="saveError" class="inline-error" role="alert">{{ saveError }}</p>
            <p v-else-if="saveRequirement" class="save-requirement-hint">{{ saveRequirement }}</p>
            <div class="drawer-actions">
              <button v-if="selectedVoice" class="delete" type="button" @click="remove(selectedVoice)">
                <Trash2 :size="15" /> 删除
              </button>
              <button v-if="selectedVoice" class="copy" type="button" @click="duplicateVoice()">
                <Copy :size="15" /> 复制
              </button>
              <button class="cancel" type="button" @click="requestClose">取消</button>
              <button
                class="save"
                type="button"
                :disabled="saving || !dirty || Boolean(saveRequirement)"
                @click="save"
              >
                {{ saving ? '保存中…' : '保存音色' }}
              </button>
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

/* Header & Toolbar */
.voice-filters,
.voice-toolbar-actions,
.drawer-actions {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.voice-filters {
  gap: 6px;
  min-width: 0;
}

.voice-center .voice-toolbar select {
  border-radius: 7px;
  font-size: 12.5px;
  max-width: 128px;
  min-height: 32px;
  min-width: 0;
}

.voice-center .voice-toolbar select.is-filtered {
  background-color: var(--primary-soft);
  border-color: #a2bdf0;
  color: #164580;
  font-weight: 650;
}

.voice-primary,
.drawer-actions .save {
  align-items: center;
  background: var(--primary);
  border: 1px solid var(--primary);
  border-radius: 7px;
  box-shadow: 0 1px 2px rgba(7, 91, 245, 0.18);
  color: #fff;
  display: inline-flex;
  font-size: 12.5px;
  font-weight: 650;
  gap: 5px;
  justify-content: center;
  min-height: 32px;
  padding: 4px 11px;
  transition: background-color .14s ease, border-color .14s ease, box-shadow .14s ease;
  user-select: none;
  white-space: nowrap;
}

.voice-primary:hover,
.drawer-actions .save:hover:enabled {
  background: var(--primary-hover);
  border-color: var(--primary-hover);
  box-shadow: 0 4px 12px rgba(7, 91, 245, 0.24);
}

.clear-filters,
.voice-refresh,
.icon-button,
.voice-row-actions button,
.reference-card button:not(.audio-player-toggle),
.reference-card a,
.drawer-actions button:not(.save),
.voice-drawer > header button {
  align-items: center;
  background: #fff;
  border: 1px solid #dce3ee;
  border-radius: 6px;
  color: var(--ink);
  display: inline-flex;
  font-size: 12px;
  gap: 5px;
  justify-content: center;
  min-height: 28px;
  padding: 3px 8px;
}

.voice-toolbar-actions button {
  min-height: 32px;
  white-space: nowrap;
}

.voice-refresh.icon-only {
  padding: 0;
  width: 32px;
}

.icon-button,
.voice-row-actions .more-trigger,
.voice-drawer > header button {
  min-width: 34px;
  padding: 0;
}

.clear-filters:hover,
.voice-refresh:hover:enabled,
.icon-button:hover:enabled,
.voice-row-actions button:hover,
.reference-card button:not(.audio-player-toggle):hover,
.reference-card a:hover,
.drawer-actions button:not(.save):hover,
.voice-drawer > header button:hover {
  background: #f0f5ff;
  border-color: #b7cef6;
}

.icon-button:disabled {
  cursor: not-allowed;
  opacity: 0.42;
}

/* Table Card (6 balanced columns, zero horizontal scroll on desktop) */
.voice-table-card {
  background: #fff;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  overflow: hidden;
}

.voice-table-head,
.voice-table-row {
  align-items: center;
  display: grid;
  gap: 10px;
  grid-template-columns: minmax(0, 2.25fr) minmax(118px, 1.1fr) minmax(0, 1.45fr) 82px 86px 86px;
  padding: 7px 12px;
}

.voice-table-head {
  background: var(--surface-soft);
  border-bottom: 1px solid var(--line);
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 650;
  position: sticky;
  top: 0;
  user-select: none;
  z-index: 1;
}

.voice-table-head .head-actions {
  text-align: right;
}

.voice-center .voice-table-row {
  border-top: 1px solid #edf0f6;
  font-size: 12.5px;
  min-height: 50px;
  transition: background-color 0.14s ease;
}

.voice-center .voice-table-row:first-of-type {
  border-top: 0;
}

.voice-table-row:hover {
  background: #f8fbff;
}

.voice-table-row.is-active-preview {
  background: #f4f8ff;
}

.voice-table-row.is-playing {
  background: #eef4ff;
  box-shadow: inset 3px 0 0 var(--primary);
}

.voice-table-row > * {
  min-width: 0;
}

/* Column 1: Identity + Tags */
.voice-identity {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.voice-name {
  align-items: center;
  background: transparent;
  border: 0;
  color: var(--ink);
  display: flex;
  gap: 10px;
  min-height: 0;
  padding: 0;
  text-align: left;
  width: 100%;
}

.voice-name:hover strong {
  color: var(--primary);
}

.voice-name i {
  align-items: center;
  background: #e8efff;
  border-radius: 9px;
  color: #205be7;
  display: flex;
  flex: none;
  height: 36px;
  justify-content: center;
  width: 36px;
}

.voice-name i.avatar-zh { background: #e8efff; color: #205be7; }
.voice-name i.avatar-en { background: #ede9fe; color: #6d28d9; }
.voice-name i.avatar-yue { background: #e6f6f4; color: #0f766e; }

.voice-name-text {
  min-width: 0;
}

.voice-name strong,
.voice-name small,
.reference-file strong {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.voice-name strong {
  font-size: 14px;
  font-weight: 650;
  line-height: 1.3;
}

.voice-name small {
  color: var(--ink-soft);
  font-size: 12px;
  margin-top: 2px;
}

.voice-row-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  padding-left: 46px;
}

.voice-tag-chip {
  background: #f1f5fa;
  border: 1px solid #e2e8f2;
  border-radius: 999px;
  color: #4b5c74;
  font-size: 11px;
  font-weight: 550;
  line-height: 1.2;
  min-height: 20px;
  padding: 2px 8px;
  transition: background-color 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.voice-tag-chip:hover,
.voice-tag-chip.is-active {
  background: var(--primary-soft);
  border-color: #a9c4f7;
  color: #164580;
}

.voice-tag-more {
  align-items: center;
  color: var(--ink-soft);
  display: inline-flex;
  font-size: 11px;
  padding: 0 3px;
}

/* Column 2: Engine & Language */
.voice-engine-cell {
  display: grid;
  gap: 4px;
  justify-items: start;
}

.engine-pill {
  align-items: center;
  border-radius: 6px;
  display: inline-flex;
  font-size: 12px;
  font-weight: 650;
  gap: 5px;
  line-height: 1.2;
  padding: 3px 8px;
  white-space: nowrap;
}

.engine-pill em {
  background: rgba(255, 255, 255, 0.72);
  border-radius: 4px;
  font-size: 10px;
  font-style: normal;
  font-weight: 650;
  padding: 1px 4px;
}

.engine-pill[data-tone="cloud"] { background: #e8f1ff; color: #164eae; }
.engine-pill[data-tone="violet"] { background: #f2edff; color: #5b21b6; }
.engine-pill[data-tone="teal"] { background: #e6f6f2; color: #0f766e; }
.engine-pill[data-tone="slate"] { background: #eef2f7; color: #334155; }

.voice-center .voice-language {
  color: var(--ink-soft);
  display: block;
  font-size: 12px;
}

/* Column 3: Reference text */
.voice-ref-cell {
  min-width: 0;
}

.voice-ref-preview {
  color: #36455d;
  font-size: 12.5px;
  line-height: 1.45;
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.voice-ref-optional {
  color: #94a3b8;
  font-size: 12px;
}

.voice-center .voice-badge {
  align-items: center;
  border-radius: 6px;
  display: inline-flex;
  font-size: 12px;
  font-weight: 600;
  gap: 5px;
  padding: 3px 8px;
  white-space: nowrap;
}

.voice-badge::before {
  background: currentColor;
  border-radius: 50%;
  content: '';
  height: 5px;
  width: 5px;
}

.voice-badge.orange {
  background: #fff1df;
  color: #a65200;
}

/* Column 4: Usage */
.voice-usage {
  display: grid;
  gap: 3px;
  justify-items: start;
}

.voice-usage-label {
  display: none;
}

.usage-count {
  color: var(--ink);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.usage-count.is-zero {
  color: #94a3b8;
  font-weight: 450;
}

.running-badge {
  align-items: center;
  background: #e4f8f0;
  border-radius: 999px;
  color: #087653;
  display: inline-flex;
  font-size: 11px;
  font-weight: 650;
  gap: 4px;
  padding: 1px 7px;
  white-space: nowrap;
}

.running-badge::before {
  background: #079b6a;
  border-radius: 50%;
  content: '';
  height: 5px;
  width: 5px;
}

/* Column 5: Audio */
.table-audio {
  align-items: center;
  display: flex;
  gap: 8px;
}

.table-audio audio {
  display: none;
}

.row-play,
.reference-card :deep(.audio-player-toggle) {
  align-items: center;
  background: #fff;
  border: 1px solid #d4e0fa;
  border-radius: 50%;
  color: var(--primary);
  display: inline-flex;
  flex: none;
  height: 32px;
  justify-content: center;
  min-height: 32px;
  padding: 0;
  transition: background-color 0.14s ease, color 0.14s ease, border-color 0.14s ease;
  width: 32px;
}

.row-play:hover,
.reference-card :deep(.audio-player-toggle:hover) {
  background: var(--primary-soft);
  border-color: #9ebcf6;
}

.is-playing .row-play,
.voice-preview-bar :deep(.audio-player-toggle) {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
}

.voice-center .voice-duration {
  color: var(--ink-soft);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

/* Column 6: Actions */
.voice-row-actions {
  display: flex;
  gap: 6px;
  justify-content: flex-end;
}

.voice-row-actions button {
  white-space: nowrap;
}

/* Empty State */
.voice-table-empty {
  align-items: center;
  color: var(--ink-soft);
  display: flex;
  flex-direction: column;
  gap: 6px;
  justify-content: center;
  min-height: 180px;
  padding: 24px;
}

.voice-table-empty strong {
  color: var(--ink);
  font-size: 14px;
}

.voice-table-empty small {
  font-size: 12px;
}

.voice-table-empty button {
  background: var(--primary-soft);
  border: 1px solid #c4d7fb;
  border-radius: 7px;
  color: var(--primary);
  font-weight: 600;
  margin-top: 6px;
  padding: 5px 12px;
}

/* Floating Preview Dock */
.voice-preview-bar {
  align-items: center;
  background: #fff;
  border: 1px solid #d4e1fb;
  border-radius: 12px;
  box-shadow: 0 8px 28px rgba(23, 43, 77, 0.12);
  display: flex;
  gap: 12px;
  margin-top: 10px;
  padding: 10px 14px;
}

.preview-nav {
  display: flex;
  flex: none;
  gap: 4px;
}

.voice-preview-label {
  flex: 0 1 240px;
  min-width: 0;
  pointer-events: none;
}

.voice-preview-bar :deep(.audio-player) {
  background: transparent;
  border: 0;
  flex: 1;
  grid-template-columns: 36px auto minmax(0, 1fr) auto 34px;
  min-width: 0;
  padding: 0;
}

.voice-preview-bar :deep(.audio-player-toggle) {
  border-radius: 50%;
  height: 36px;
  width: 36px;
}

.voice-preview-bar :deep(.audio-player-time) {
  color: var(--ink-soft);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.voice-preview-bar :deep(.audio-player-progress) {
  accent-color: var(--primary);
  min-width: 0;
}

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

.voice-preview-bar :deep(.audio-player-mute:hover) {
  background: var(--primary-soft);
}

.preview-dock-enter-active,
.preview-dock-leave-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}

.preview-dock-enter-from,
.preview-dock-leave-to {
  opacity: 0;
  transform: translateY(8px);
}

/* Teleported Floating Menu */
.voice-more-panel {
  background: #fff;
  border: 1px solid #d9e2ef;
  border-radius: 10px;
  box-shadow: 0 10px 28px rgba(23, 35, 61, 0.16);
  display: grid;
  gap: 2px;
  min-width: 148px;
  padding: 5px;
  position: fixed;
  z-index: 120;
}

.voice-more-panel.is-upward {
  transform: translateY(-100%);
}

.voice-more-panel button,
.voice-more-panel a {
  align-items: center;
  background: transparent;
  border: 0;
  border-radius: 7px;
  color: var(--ink);
  display: flex;
  font-size: 13px;
  gap: 8px;
  justify-content: flex-start;
  min-height: 34px;
  padding: 6px 10px;
  text-decoration: none;
  white-space: nowrap;
}

.voice-more-panel button:hover,
.voice-more-panel a:hover {
  background: #f1f6ff;
}

.voice-more-panel .menu-divider {
  border: 0;
  border-top: 1px solid #edf1f7;
  margin: 3px 4px;
}

.voice-more-panel .danger,
.drawer-actions .delete {
  color: #c22e3d;
}

.voice-more-panel .danger:hover {
  background: #fff1f2;
}

/* Drawer */
.voice-overlay {
  background: rgba(25, 41, 68, 0.34);
  inset: 0;
  position: fixed;
  z-index: 105;
}

:global(body:has(.voice-overlay)) {
  overflow: hidden;
}

.voice-drawer {
  background: #fff;
  border-left: 1px solid #dfe5ef;
  box-shadow: -12px 0 40px rgba(25, 37, 55, 0.14);
  display: flex;
  flex-direction: column;
  inset: 0 0 0 auto;
  position: absolute;
  width: min(540px, 100%);
}

.voice-drawer > header {
  align-items: flex-start;
  border-bottom: 1px solid #e7ebf1;
  display: flex;
  gap: 12px;
  justify-content: space-between;
  padding: 18px clamp(16px, 3vw, 26px);
}

.drawer-title-group {
  min-width: 0;
}

.voice-drawer > header h2 {
  font-size: 20px;
  margin: 0;
}

.drawer-meta {
  color: var(--ink-soft);
  display: flex;
  flex-wrap: wrap;
  font-size: 12px;
  gap: 5px;
  margin: 4px 0 0;
}

.meta-running {
  color: #087653;
  font-weight: 600;
}

.drawer-content {
  flex: 1;
  overflow: auto;
  overscroll-behavior: contain;
  padding-inline: clamp(16px, 3vw, 26px);
}

.drawer-section {
  border-bottom: 1px solid #e8ecf2;
  display: grid;
  gap: 14px;
  padding: 18px 0;
}

.drawer-section:last-child {
  border-bottom: 0;
}

.drawer-section h2 {
  align-items: center;
  display: flex;
  font-size: 14px;
  font-weight: 700;
  gap: 5px;
  margin: 0;
}

.drawer-section h2 small {
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 500;
  margin-left: auto;
}

.drawer-field {
  display: grid;
  gap: 6px;
  min-width: 0;
}

.drawer-field > :is(span, label),
.field-hint {
  color: var(--ink-soft);
  font-size: 13px;
}

.drawer-field > :is(span, label) {
  align-items: center;
  color: #36455d;
  display: flex;
  font-weight: 600;
  gap: 4px;
}

.field-inline-count {
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 500;
  margin-left: auto;
}

.required-mark {
  color: #c22e3d;
  font-size: 12px;
}

.drawer-field input,
.drawer-field select,
.drawer-section textarea {
  min-width: 0;
  width: 100%;
}

.drawer-field input,
.drawer-section textarea {
  padding-inline: 11px;
}

.drawer-section textarea {
  display: block;
  min-height: 100px;
  resize: vertical;
}

/* Segmented Language Picker */
.language-segmented {
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 9px;
  display: grid;
  gap: 4px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  padding: 3px;
}

.language-segmented button {
  background: transparent;
  border: 0;
  border-radius: 7px;
  color: #4b5c74;
  font-size: 13px;
  font-weight: 600;
  min-height: 34px;
  padding: 4px 10px;
  transition: background-color 0.14s ease, color 0.14s ease, box-shadow 0.14s ease;
}

.language-segmented button:hover {
  color: var(--ink);
}

.language-segmented button.is-selected {
  background: #fff;
  box-shadow: 0 1px 3px rgba(23, 35, 61, 0.1);
  color: var(--primary);
}

/* Tag Editor */
.tag-editor {
  align-items: center;
  background: #fff;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  cursor: text;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 40px;
  padding: 5px 8px;
}

.tag-editor:focus-within {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-soft);
}

.tag-editor input {
  border: 0;
  box-shadow: none;
  flex: 1 1 120px;
  font-size: 13px;
  min-height: 26px;
  outline: none;
  padding: 2px 4px;
  width: auto;
}

.editor-tag-chip {
  align-items: center;
  background: var(--primary-soft);
  border: 1px solid #c3d6fa;
  border-radius: 999px;
  color: #164580;
  display: inline-flex;
  font-size: 12px;
  font-weight: 600;
  gap: 4px;
  padding: 2px 6px 2px 8px;
}

.editor-tag-chip button {
  align-items: center;
  background: transparent;
  border: 0;
  border-radius: 50%;
  color: #4669a3;
  display: inline-flex;
  height: 18px;
  justify-content: center;
  min-height: 0;
  padding: 0;
  width: 18px;
}

.editor-tag-chip button:hover {
  background: #d5e4ff;
  color: #0e356d;
}

.tag-suggestions {
  align-items: center;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 2px;
}

.suggestion-label {
  color: var(--ink-soft);
  font-size: 12px;
}

.suggestion-chip {
  background: #f5f8fc;
  border: 1px dashed #cbd5e1;
  border-radius: 999px;
  color: #475569;
  font-size: 11.5px;
  min-height: 24px;
  padding: 2px 9px;
}

.suggestion-chip:hover {
  background: var(--primary-soft);
  border-color: #9ebcf6;
  border-style: solid;
  color: var(--primary);
}

/* Audio Drop Wrapper (supports drag-to-replace too) */
.audio-drop-wrapper {
  border-radius: 9px;
  position: relative;
}

.audio-drop-wrapper.is-dragging .reference-card,
.audio-drop-wrapper.is-dragging .audio-drop {
  background: #e9f2ff;
  border-color: var(--primary);
}

.drag-replace-overlay {
  align-items: center;
  background: rgba(238, 244, 255, 0.92);
  border: 1.5px dashed var(--primary);
  border-radius: 9px;
  color: var(--primary);
  display: flex;
  font-size: 13px;
  font-weight: 650;
  inset: 0;
  justify-content: center;
  pointer-events: none;
  position: absolute;
  z-index: 2;
}

.reference-card {
  background: #f8faff;
  border: 1px solid #dce7fb;
  border-radius: 9px;
  grid-template-columns: 32px minmax(0, 1fr) auto auto;
  padding: 10px;
}

.reference-file {
  min-width: 0;
}

.reference-file strong {
  font-size: 13px;
}

.reference-file small {
  color: var(--ink-soft);
  display: block;
  font-size: 12px;
  margin-top: 2px;
}

.reference-card button:not(.audio-player-toggle),
.reference-card a {
  white-space: nowrap;
}

.audio-drop {
  align-items: center;
  background: #f7faff;
  border: 1.5px dashed #9bb5df;
  border-radius: 9px;
  color: #214b87;
  display: flex;
  gap: 12px;
  justify-content: center;
  min-height: 88px;
  padding: 10px 14px;
  text-align: left;
  width: 100%;
}

.audio-drop > * {
  pointer-events: none;
}

.audio-drop > svg {
  background: #eaf1ff;
  border-radius: 8px;
  box-sizing: content-box;
  flex: none;
  padding: 8px;
}

.audio-drop span {
  display: grid;
  gap: 3px;
}

.audio-drop:hover {
  background: #edf4ff;
  border-color: var(--primary);
}

/* Speed Slider */
.speed-control {
  align-items: center;
  display: flex;
  gap: 10px;
}

.speed-control span {
  color: #36455d;
  flex: none;
  font-size: 13px;
  font-weight: 600;
}

.speed-control input {
  flex: 1;
  min-width: 0;
}

.speed-control b {
  flex: none;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  text-align: right;
  width: 44px;
}

.speed-reset {
  align-items: center;
  background: #f5f8fc;
  border: 1px solid #dbe2ee;
  border-radius: 6px;
  color: var(--ink-soft);
  display: inline-flex;
  height: 28px;
  justify-content: center;
  min-height: 0;
  padding: 0;
  width: 28px;
}

.speed-reset:hover {
  background: var(--primary-soft);
  color: var(--primary);
}

.inline-error,
.field-hint,
.save-requirement-hint {
  font-size: 12.5px;
  margin: 0;
}

.inline-error {
  color: #c22e3d;
}

.save-requirement-hint {
  color: #7c5600;
  margin-bottom: 8px;
}

/* Drawer Footer */
.voice-drawer > footer {
  background: #fafcff;
  border-top: 1px solid #e3e8ef;
  padding: 14px clamp(16px, 3vw, 26px);
}

.voice-drawer > footer .inline-error {
  margin-bottom: 8px;
}

.drawer-actions {
  gap: 8px;
  justify-content: flex-end;
}

.drawer-actions .delete {
  margin-right: auto;
}

.drawer-actions .save {
  min-width: 92px;
}

.drawer-actions .save:disabled {
  background: #e2e9f8;
  border-color: #e2e9f8;
  color: #586d93;
  cursor: not-allowed;
  opacity: 1;
}

.drawer-enter-active,
.drawer-leave-active {
  transition: opacity 0.18s ease;
}

.drawer-enter-active .voice-drawer,
.drawer-leave-active .voice-drawer {
  transition: transform 0.18s ease;
}

.drawer-enter-from,
.drawer-leave-to {
  opacity: 0;
}

.drawer-enter-from .voice-drawer,
.drawer-leave-to .voice-drawer {
  transform: translateX(100%);
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

/* Responsive Container Queries */
@container (max-width: 860px) {
  .voice-table-head {
    display: none;
  }

  .voice-table-row {
    gap: 10px 12px;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    padding: 14px;
  }

  .voice-identity,
  .voice-ref-cell {
    grid-column: 1 / -1;
  }

  .voice-row-tags {
    padding-left: 0;
  }

  .voice-usage-label {
    color: var(--ink-soft);
    display: block;
    font-size: 11px;
  }

  .voice-row-actions {
    grid-column: 1 / -1;
    justify-content: flex-start;
  }
}

@container (max-width: 600px) {
  .voice-preview-bar {
    display: grid;
    gap: 8px;
    grid-template-columns: auto minmax(0, 1fr) 34px;
  }

  .voice-preview-bar :deep(.audio-player) {
    grid-column: 1 / -1;
    grid-row: 2;
  }

  .preview-close {
    grid-column: 3;
    grid-row: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .drawer-enter-active,
  .drawer-leave-active,
  .drawer-enter-active .voice-drawer,
  .drawer-leave-active .voice-drawer,
  .preview-dock-enter-active,
  .preview-dock-leave-active {
    transition: none;
  }
}
</style>
