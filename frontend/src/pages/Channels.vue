<script setup lang="ts">
import PublishingDialog from '../components/common/PublishingDialog.vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import {
  Check,
  CheckCircle2,
  ChevronRight,
  Copy,
  Download,
  Eye,
  FileSpreadsheet,
  FileText,
  FolderOpen,
  ListTodo,
  Pencil,
  Play,
  Plus,
  Power,
  RefreshCw,
  RotateCcw,
  Save,
  Sliders,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-vue-next'
import SearchField from '../components/common/SearchField.vue'
import Stage1ImportDrawer from '../components/common/Stage1ImportDrawer.vue'
import {
  channelAssetDownloadUrl,
  createChannel,
  createChannelPrompt,
  createChannelTopic,
  deleteChannel,
  deleteChannelAsset,
  deleteChannelPrompt,
  deleteChannelTopic,
  exportChannelBundle,
  getChannelMeta,
  importChannelBundle,
  listChannelPrompts,
  listChannels,
  listChannelTopics,
  previewChannelAsset,
  previewChannelImport,
  updateChannel,
  updateChannelPrompt,
  updateChannelTopic,
  uploadChannelAsset,
  type ChannelAssetKind,
  type ChannelCliProvider,
  type ChannelImportPreview,
  type ChannelItem,
  type ChannelMeta,
  type ChannelOutputContract,
  type ChannelPromptItem,
  type ChannelPromptRole,
  type ChannelTopicItem,
  type ChannelTopicStatus,
} from '../api/channels'
import { listVoices, type VoiceProfile } from '../api/voices'
import { confirmAction, showToast } from '../services/feedback'
import {
  CHANNEL_ASPECT_RATIO_OPTIONS,
  CHANNEL_CLI_PROVIDER_OPTIONS,
  CHANNEL_LANGUAGE_OPTIONS,
  OUTPUT_CONTRACT_LABELS,
  OUTPUT_CONTRACT_SHORT_LABELS,
  PROMPT_ROLE_DEFAULTS,
  REQUIRED_INPUT_LABELS,
  REQUIRED_INPUT_PRESETS,
  STORYBOARD_BATCH_SIZE_OPTIONS,
  STORYBOARD_CONCURRENCY_OPTIONS,
  STORYBOARD_EXECUTION_OPTIONS,
  STORYBOARD_REPAIR_ROUND_OPTIONS,
  STORYBOARD_ROUTING_OPTIONS,
  TOPIC_STATUS_META,
  formatLanguageShort,
  withCurrentOption,
} from '../utils/channelOptions'

function notify(message: string, tone: 'success' | 'warning' | 'error' = 'success') {
  showToast({ title: message, tone: tone === 'error' ? 'danger' : tone })
}

async function confirm(message: string) {
  return confirmAction({
    title: message,
    description: '此操作不可撤销，请确认继续。',
    confirmText: '确认',
    tone: 'danger',
  })
}

const publishing = ref<{ channel?: string; voice?: string }>()

const router = useRouter()
const loading = ref(false)
const saving = ref(false)
const exporting = ref(false)
const deletingChannel = ref(false)
const uploadingAsset = ref<ChannelAssetKind | null>(null)
const togglingPromptId = ref<string | null>(null)
const updatingTopicStatusId = ref<string | null>(null)
const stage1TestOpen = ref(false)
const stage1TestChannelId = ref<string | undefined>(undefined)

function openStage1Test(channelId?: string) {
  stage1TestChannelId.value = channelId || selectedChannel.value?.id || undefined
  stage1TestOpen.value = true
}

function handleStage1OpenBook(bookId: string) {
  stage1TestOpen.value = false
  void router.push({ path: '/shot-books', query: { book: bookId } })
}

const channels = ref<ChannelItem[]>([])
const voices = ref<VoiceProfile[]>([])
const meta = ref<ChannelMeta>({
  prompt_roles: [],
  output_contracts: ['stage1_master_json', 'publish_kit_json', 'markdown', 'plain_text', 'image', 'custom'],
  topic_statuses: ['planned', 'scripting', 'voiced', 'producing', 'published'],
  cli_providers: ['codex', 'antigravity', 'inherit_global'],
})

const selectedId = ref<string | null>(null)
const activeTab = ref<'settings' | 'assets' | 'prompts' | 'topics'>('settings')
const prompts = ref<ChannelPromptItem[]>([])
const topics = ref<ChannelTopicItem[]>([])

// Sidebar & list filters
const channelSearch = ref('')
const channelReadyFilter = ref<'all' | 'ready' | 'missing'>('all')
const promptRoleFilter = ref<string>('all')
const topicSearch = ref('')
const topicStatusFilter = ref<string>('all')

// Copy feedback
const copiedKey = ref<string | null>(null)
let copiedTimer: ReturnType<typeof setTimeout> | undefined

function triggerCopied(key: string) {
  copiedKey.value = key
  if (copiedTimer) clearTimeout(copiedTimer)
  copiedTimer = setTimeout(() => {
    copiedKey.value = null
  }, 1500)
}

async function copyText(text: string, key: string, successMessage: string) {
  try {
    await navigator.clipboard.writeText(text)
    triggerCopied(key)
    notify(successMessage, 'success')
  } catch {
    notify('复制失败，请手动选中复制', 'warning')
  }
}

onBeforeUnmount(() => {
  if (copiedTimer) clearTimeout(copiedTimer)
})

const selectedChannel = computed(() => channels.value.find(c => c.id === selectedId.value) ?? null)

const filteredChannels = computed(() => {
  const term = channelSearch.value.trim().toLowerCase()
  return channels.value.filter((ch) => {
    if (channelReadyFilter.value === 'ready' && !ch.storyboard_prompt_ready) return false
    if (channelReadyFilter.value === 'missing' && ch.storyboard_prompt_ready) return false
    if (!term) return true
    return (
      ch.name.toLowerCase().includes(term)
      || ch.code.toLowerCase().includes(term)
      || ch.display_title.toLowerCase().includes(term)
      || (ch.voice_profile_name || '').toLowerCase().includes(term)
    )
  })
})

const filteredPrompts = computed(() => {
  if (promptRoleFilter.value === 'all') return prompts.value
  return prompts.value.filter(p => p.role === promptRoleFilter.value)
})

const filteredTopics = computed(() => {
  const term = topicSearch.value.trim().toLowerCase()
  return topics.value.filter((t) => {
    if (topicStatusFilter.value !== 'all' && t.status !== topicStatusFilter.value) return false
    if (!term) return true
    return (
      t.title.toLowerCase().includes(term)
      || t.episode_code.toLowerCase().includes(term)
      || t.target_keyword.toLowerCase().includes(term)
      || t.core_angle.toLowerCase().includes(term)
    )
  })
})

const roleLabelMap = computed(() => {
  const map: Record<string, string> = {}
  for (const item of meta.value.prompt_roles) map[item.value] = item.label
  return map
})

const outputContractOptions = computed(() =>
  meta.value.output_contracts.map(contract => ({
    value: contract,
    label: OUTPUT_CONTRACT_LABELS[contract] || contract,
  })),
)

// Basic & automation settings form
const form = reactive({
  name: '',
  code: '',
  display_title: '',
  description: '',
  language: 'en',
  aspect_ratio: '16:9',
  voice_profile_id: '' as string,
  cli_provider: 'codex' as ChannelCliProvider,
  auto_trigger_stage1: false,
  auto_continue_deepseek: false,
  routing_mode: 'hybrid' as 'hybrid' | 'all_pro' | 'all_flash',
  batch_size: 15,
  concurrency: 3,
  max_repair_rounds: 2,
  execution_mode: 'immediate' as 'off_peak' | 'immediate',
  auto_import: true,
})

const languageOptions = computed(() => withCurrentOption(CHANNEL_LANGUAGE_OPTIONS, form.language))
const aspectRatioOptions = computed(() => withCurrentOption(CHANNEL_ASPECT_RATIO_OPTIONS, form.aspect_ratio))
const batchSizeOptions = computed(() =>
  withCurrentOption(STORYBOARD_BATCH_SIZE_OPTIONS, form.batch_size, v => `${v} 镜头 / 批（当前）`),
)
const concurrencyOptions = computed(() =>
  withCurrentOption(STORYBOARD_CONCURRENCY_OPTIONS, form.concurrency, v => `${v} 并发（当前）`),
)
const repairRoundOptions = computed(() =>
  withCurrentOption(STORYBOARD_REPAIR_ROUND_OPTIONS, form.max_repair_rounds, v => `${v} 轮（当前）`),
)

const isSettingsDirty = computed(() => {
  const ch = selectedChannel.value
  if (!ch) return false
  const defaults = ch.storyboard_defaults
  return (
    form.name.trim() !== ch.name
    || form.code.trim() !== ch.code
    || form.display_title.trim() !== ch.display_title
    || form.description.trim() !== ch.description
    || form.language !== ch.language
    || form.aspect_ratio !== ch.aspect_ratio
    || form.voice_profile_id !== (ch.voice_profile_id || '')
    || form.cli_provider !== ch.cli_provider
    || form.auto_trigger_stage1 !== ch.auto_trigger_stage1
    || form.auto_continue_deepseek !== ch.auto_continue_deepseek
    || form.routing_mode !== (defaults?.routing_mode || 'hybrid')
    || Number(form.batch_size) !== (defaults?.batch_size || 15)
    || Number(form.concurrency) !== (defaults?.concurrency || 3)
    || Number(form.max_repair_rounds) !== (defaults?.max_repair_rounds ?? 2)
    || form.execution_mode !== (defaults?.execution_mode || 'immediate')
    || form.auto_import !== (defaults?.auto_import ?? true)
  )
})

// Dialog refs
const createDialog = ref<HTMLDialogElement>()
const importDialog = ref<HTMLDialogElement>()
const promptDialog = ref<HTMLDialogElement>()
const topicDialog = ref<HTMLDialogElement>()
const assetPreviewDialog = ref<HTMLDialogElement>()

// Create channel dialog state
const newChannelName = ref('')
const newChannelDisplayTitle = ref('')
const newChannelLanguage = ref('en')
const newChannelAspectRatio = ref('16:9')
const newChannelVoiceId = ref('')
const newChannelNameInput = ref<HTMLInputElement>()

// Import dialog state
const importFileInput = ref<HTMLInputElement | null>(null)
const importRawBundle = ref<Record<string, unknown> | null>(null)
const importPreview = ref<ChannelImportPreview | null>(null)
const importTargetChannelId = ref<string>('')
const importReplacePrompts = ref(false)
const importing = ref(false)

// Asset preview dialog state
const assetPreviewModal = ref<{ kind: ChannelAssetKind; filename: string; content: string; truncated: boolean } | null>(null)

// Prompt editor dialog state
const editingPromptId = ref<string | null>(null)
const promptForm = reactive({
  role: 'storyboard_stage1' as ChannelPromptRole,
  title: '',
  usage_notes: '',
  content: '',
  required_inputs: [] as string[],
  output_contract: 'stage1_master_json' as ChannelOutputContract,
  is_enabled: true,
})
const customInputDraft = ref('')

// Topic editor dialog state
const editingTopicId = ref<string | null>(null)
const topicForm = reactive({
  episode_code: '',
  title: '',
  target_keyword: '',
  core_angle: '',
  rationale: '',
  outline_text: '',
  status: 'planned' as ChannelTopicStatus,
})

function syncFormFromChannel(ch: ChannelItem | null) {
  if (!ch) return
  form.name = ch.name
  form.code = ch.code
  form.display_title = ch.display_title
  form.description = ch.description
  form.language = ch.language || 'en'
  form.aspect_ratio = ch.aspect_ratio || '16:9'
  form.voice_profile_id = ch.voice_profile_id || ''
  form.cli_provider = ch.cli_provider
  form.auto_trigger_stage1 = ch.auto_trigger_stage1
  form.auto_continue_deepseek = ch.auto_continue_deepseek
  form.routing_mode = ch.storyboard_defaults?.routing_mode || 'hybrid'
  form.batch_size = ch.storyboard_defaults?.batch_size || 15
  form.concurrency = ch.storyboard_defaults?.concurrency || 3
  form.max_repair_rounds = ch.storyboard_defaults?.max_repair_rounds ?? 2
  form.execution_mode = ch.storyboard_defaults?.execution_mode || 'immediate'
  form.auto_import = ch.storyboard_defaults?.auto_import ?? true
}

function handleResetSettings() {
  syncFormFromChannel(selectedChannel.value)
  notify('已撤销未保存的更改', 'warning')
}

let detailRequestSeq = 0

async function loadAll(preserveSelection = true, preferredId?: string) {
  loading.value = true
  try {
    const [m, chList, vList] = await Promise.all([
      getChannelMeta(),
      listChannels(),
      listVoices(),
    ])
    meta.value = m
    channels.value = chList
    voices.value = vList
    const prevId = selectedId.value
    const nextId = preferredId && chList.some(c => c.id === preferredId)
      ? preferredId
      : (preserveSelection && prevId && chList.some(c => c.id === prevId))
        ? prevId
        : (chList[0]?.id ?? null)
    const selectionChanged = nextId !== prevId
    selectedId.value = nextId
    if (!selectionChanged) {
      if (!isSettingsDirty.value) {
        syncFormFromChannel(selectedChannel.value)
      }
      if (nextId) {
        await loadChannelDetails(nextId)
      } else {
        prompts.value = []
        topics.value = []
      }
    }
  } catch (err) {
    notify(err instanceof Error ? err.message : '加载频道列表失败', 'error')
  } finally {
    loading.value = false
  }
}

async function loadChannelDetails(channelId: string) {
  const seq = ++detailRequestSeq
  try {
    const [pList, tList] = await Promise.all([
      listChannelPrompts(channelId),
      listChannelTopics(channelId),
    ])
    if (seq !== detailRequestSeq || selectedId.value !== channelId) return
    prompts.value = pList
    topics.value = tList
  } catch (err) {
    if (seq !== detailRequestSeq || selectedId.value !== channelId) return
    notify(err instanceof Error ? err.message : '加载频道详情失败', 'error')
  }
}

watch(selectedId, async (id) => {
  promptRoleFilter.value = 'all'
  topicStatusFilter.value = 'all'
  topicSearch.value = ''
  syncFormFromChannel(selectedChannel.value)
  if (id) {
    await loadChannelDetails(id)
  } else {
    prompts.value = []
    topics.value = []
  }
})

function openDialog(el?: HTMLDialogElement) {
  if (el && !el.open) el.showModal()
}

function closeDialog(el?: HTMLDialogElement, blocked = false) {
  if (blocked || !el?.open) return
  el.close()
}

function onBackdropClick(event: MouseEvent, el?: HTMLDialogElement, blocked = false) {
  if (event.target === el) closeDialog(el, blocked)
}

async function openCreateModal() {
  newChannelName.value = ''
  newChannelDisplayTitle.value = ''
  newChannelLanguage.value = 'en'
  newChannelAspectRatio.value = '16:9'
  newChannelVoiceId.value = ''
  openDialog(createDialog.value)
  await nextTick()
  newChannelNameInput.value?.focus()
}

async function handleCreateChannel() {
  if (saving.value) return
  if (!newChannelName.value.trim()) {
    notify('请输入频道名称', 'warning')
    return
  }
  saving.value = true
  try {
    const created = await createChannel({
      name: newChannelName.value.trim(),
      display_title: newChannelDisplayTitle.value.trim(),
      language: newChannelLanguage.value,
      aspect_ratio: newChannelAspectRatio.value,
      voice_profile_id: newChannelVoiceId.value || null,
    })
    closeDialog(createDialog.value)
    await loadAll(false, created.id)
    notify(`已创建频道「${created.name}」`, 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '创建频道失败', 'error')
  } finally {
    saving.value = false
  }
}

async function handleSaveChannel() {
  if (!selectedChannel.value) return
  if (!form.name.trim()) {
    notify('频道名称不能为空', 'warning')
    return
  }
  saving.value = true
  try {
    const updated = await updateChannel(selectedChannel.value.id, {
      name: form.name.trim(),
      code: form.code.trim(),
      display_title: form.display_title.trim(),
      description: form.description.trim(),
      language: form.language.trim() || 'en',
      aspect_ratio: form.aspect_ratio.trim() || '16:9',
      voice_profile_id: form.voice_profile_id || null,
      cli_provider: form.cli_provider,
      auto_trigger_stage1: form.auto_trigger_stage1,
      auto_continue_deepseek: form.auto_continue_deepseek,
      storyboard_defaults: {
        routing_mode: form.routing_mode,
        batch_size: Number(form.batch_size) || 15,
        concurrency: Number(form.concurrency) || 3,
        max_repair_rounds: Number(form.max_repair_rounds) ?? 2,
        execution_mode: form.execution_mode,
        auto_import: form.auto_import,
      },
    })
    const idx = channels.value.findIndex(c => c.id === updated.id)
    if (idx >= 0) channels.value[idx] = updated
    syncFormFromChannel(updated)
    notify('频道设置已保存', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '保存频道失败', 'error')
  } finally {
    saving.value = false
  }
}

async function handleDeleteChannel() {
  const ch = selectedChannel.value
  if (!ch || deletingChannel.value) return
  const ok = await confirm(`确定要删除频道「${ch.name}」及其所有频道提示词、选题和上传的资产文件吗？`)
  if (!ok) return
  deletingChannel.value = true
  try {
    await deleteChannel(ch.id)
    notify(`已删除频道「${ch.name}」`, 'success')
    await loadAll(false)
  } catch (err) {
    notify(err instanceof Error ? err.message : '删除频道失败', 'error')
  } finally {
    deletingChannel.value = false
  }
}

async function handleExportChannel() {
  const ch = selectedChannel.value
  if (!ch || exporting.value) return
  exporting.value = true
  try {
    const bundle = await exportChannelBundle(ch.id)
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `TubeAiFolw-频道包-${ch.name}.json`
    a.click()
    URL.revokeObjectURL(url)
    notify('已导出标准 v2 频道包 JSON', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '导出失败', 'error')
  } finally {
    exporting.value = false
  }
}

function triggerImportFile() {
  importFileInput.value?.click()
}

async function handleImportFileSelected(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const text = await file.text()
    const parsed = JSON.parse(text) as Record<string, unknown>
    const preview = await previewChannelImport(parsed)
    importRawBundle.value = parsed
    importPreview.value = preview
    importTargetChannelId.value = ''
    importReplacePrompts.value = false
    await nextTick()
    openDialog(importDialog.value)
  } catch (err) {
    notify(err instanceof Error ? err.message : '解析导入 JSON 失败', 'error')
  }
}

async function handleConfirmImport() {
  if (!importPreview.value || importing.value) return
  importing.value = true
  try {
    const reviewedBundle = {
      format: 'tubeaiflow-channel-bundle',
      version: 2,
      channels: importPreview.value.channels.map(ch => ({
        code: ch.code,
        name: ch.name,
        display_title: ch.display_title,
        description: ch.description,
        language: ch.language,
        aspect_ratio: ch.aspect_ratio,
        defaults: {
          cli_provider: ch.cli_provider,
          auto_trigger_stage1: ch.auto_trigger_stage1,
          auto_continue_deepseek: ch.auto_continue_deepseek,
          storyboard_defaults: ch.storyboard_defaults,
        },
        prompts: ch.prompts,
        topics: ch.topics,
      })),
    }
    const res = await importChannelBundle(reviewedBundle, {
      target_channel_id: importTargetChannelId.value || null,
      replace_prompts: importReplacePrompts.value,
    })
    closeDialog(importDialog.value)
    await loadAll(false)
    if (res.channels[0]) selectedId.value = res.channels[0].id
    activeTab.value = 'prompts'
    notify(`成功导入 ${res.channels.length} 个频道的结构化提示词`, 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '导入失败', 'error')
  } finally {
    importing.value = false
  }
}

async function handleUploadAsset(kind: ChannelAssetKind, event: Event) {
  const ch = selectedChannel.value
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!ch || !file || uploadingAsset.value) return
  uploadingAsset.value = kind
  try {
    const updated = await uploadChannelAsset(ch.id, kind, file)
    const idx = channels.value.findIndex(c => c.id === updated.id)
    if (idx >= 0) channels.value[idx] = updated
    notify('频道资产已上传', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '上传失败', 'error')
  } finally {
    uploadingAsset.value = null
  }
}

async function handlePreviewAsset(kind: ChannelAssetKind) {
  const ch = selectedChannel.value
  if (!ch) return
  try {
    const data = await previewChannelAsset(ch.id, kind)
    assetPreviewModal.value = { kind, ...data }
    await nextTick()
    openDialog(assetPreviewDialog.value)
  } catch (err) {
    notify(err instanceof Error ? err.message : '预览失败', 'error')
  }
}

function closeAssetPreview() {
  closeDialog(assetPreviewDialog.value)
  assetPreviewModal.value = null
}

async function handleDeleteAsset(kind: ChannelAssetKind) {
  const ch = selectedChannel.value
  if (!ch) return
  const ok = await confirm('确定要移除该频道资产文件吗？')
  if (!ok) return
  try {
    const updated = await deleteChannelAsset(ch.id, kind)
    const idx = channels.value.findIndex(c => c.id === updated.id)
    if (idx >= 0) channels.value[idx] = updated
    notify('已移除频道资产', 'success')
  } catch (err) {
    notify(err instanceof Error ? err.message : '移除失败', 'error')
  }
}

function applyPromptRoleDefaults(role: ChannelPromptRole) {
  const preset = PROMPT_ROLE_DEFAULTS[role]
  if (!preset) return
  promptForm.output_contract = preset.output_contract
  promptForm.required_inputs = [...preset.required_inputs]
}

function onPromptRoleChange() {
  // Only auto-apply recommended defaults when creating a new prompt
  if (!editingPromptId.value) {
    applyPromptRoleDefaults(promptForm.role)
  }
}

function addRequiredInputFromPreset(event: Event) {
  const select = event.target as HTMLSelectElement
  const val = select.value
  select.value = ''
  if (!val) return
  if (!promptForm.required_inputs.includes(val)) {
    promptForm.required_inputs.push(val)
  }
}

function addCustomRequiredInput() {
  const parts = customInputDraft.value
    .split(/[,，\s]+/)
    .map(s => s.trim())
    .filter(Boolean)
  for (const part of parts) {
    if (!promptForm.required_inputs.includes(part)) {
      promptForm.required_inputs.push(part)
    }
  }
  customInputDraft.value = ''
}

function removeRequiredInput(key: string) {
  promptForm.required_inputs = promptForm.required_inputs.filter(item => item !== key)
}

function openCreatePrompt() {
  editingPromptId.value = null
  promptForm.role = 'storyboard_stage1'
  promptForm.title = ''
  promptForm.usage_notes = ''
  promptForm.content = ''
  applyPromptRoleDefaults('storyboard_stage1')
  promptForm.is_enabled = true
  customInputDraft.value = ''
  openDialog(promptDialog.value)
}

function openEditPrompt(p: ChannelPromptItem) {
  editingPromptId.value = p.id
  promptForm.role = p.role
  promptForm.title = p.title
  promptForm.usage_notes = p.usage_notes
  promptForm.content = p.content
  promptForm.required_inputs = [...p.required_inputs]
  promptForm.output_contract = p.output_contract
  promptForm.is_enabled = p.is_enabled
  customInputDraft.value = ''
  openDialog(promptDialog.value)
}

async function handleSavePrompt() {
  const ch = selectedChannel.value
  if (!ch) return
  if (!promptForm.title.trim() || !promptForm.content.trim()) {
    notify('请填写提示词名称和正文内容', 'warning')
    return
  }
  if (customInputDraft.value.trim()) {
    addCustomRequiredInput()
  }
  saving.value = true
  try {
    if (editingPromptId.value) {
      await updateChannelPrompt(ch.id, editingPromptId.value, {
        role: promptForm.role,
        title: promptForm.title.trim(),
        usage_notes: promptForm.usage_notes.trim(),
        content: promptForm.content,
        required_inputs: [...promptForm.required_inputs],
        output_contract: promptForm.output_contract,
        is_enabled: promptForm.is_enabled,
      })
      notify('提示词已更新', 'success')
    } else {
      await createChannelPrompt(ch.id, {
        role: promptForm.role,
        title: promptForm.title.trim(),
        usage_notes: promptForm.usage_notes.trim(),
        content: promptForm.content,
        required_inputs: [...promptForm.required_inputs],
        output_contract: promptForm.output_contract,
        is_enabled: promptForm.is_enabled,
      })
      notify('提示词已新增', 'success')
    }
    closeDialog(promptDialog.value)
    await loadAll(true)
  } catch (err) {
    notify(err instanceof Error ? err.message : '保存提示词失败', 'error')
  } finally {
    saving.value = false
  }
}

async function handleTogglePromptEnabled(p: ChannelPromptItem) {
  const ch = selectedChannel.value
  if (!ch || togglingPromptId.value) return
  togglingPromptId.value = p.id
  try {
    await updateChannelPrompt(ch.id, p.id, { is_enabled: !p.is_enabled })
    notify(p.is_enabled ? `已停用「${p.title}」` : `已启用「${p.title}」`, 'success')
    await loadAll(true)
  } catch (err) {
    notify(err instanceof Error ? err.message : '更新状态失败', 'error')
  } finally {
    togglingPromptId.value = null
  }
}

async function handleDeletePrompt(p: ChannelPromptItem) {
  const ch = selectedChannel.value
  if (!ch) return
  const ok = await confirm(`确定要删除提示词「${p.title}」吗？`)
  if (!ok) return
  try {
    await deleteChannelPrompt(ch.id, p.id)
    notify('提示词已删除', 'success')
    await loadAll(true)
  } catch (err) {
    notify(err instanceof Error ? err.message : '删除失败', 'error')
  }
}

function openCreateTopic() {
  editingTopicId.value = null
  topicForm.episode_code = ''
  topicForm.title = ''
  topicForm.target_keyword = ''
  topicForm.core_angle = ''
  topicForm.rationale = ''
  topicForm.outline_text = ''
  topicForm.status = 'planned'
  openDialog(topicDialog.value)
}

function openEditTopic(t: ChannelTopicItem) {
  editingTopicId.value = t.id
  topicForm.episode_code = t.episode_code
  topicForm.title = t.title
  topicForm.target_keyword = t.target_keyword
  topicForm.core_angle = t.core_angle
  topicForm.rationale = t.rationale
  topicForm.outline_text = t.outline_text
  topicForm.status = t.status
  openDialog(topicDialog.value)
}

async function handleInlineTopicStatusChange(t: ChannelTopicItem, event: Event) {
  const ch = selectedChannel.value
  const nextStatus = (event.target as HTMLSelectElement).value as ChannelTopicStatus
  if (!ch || nextStatus === t.status) return
  updatingTopicStatusId.value = t.id
  const prevStatus = t.status
  t.status = nextStatus
  try {
    await updateChannelTopic(ch.id, t.id, { status: nextStatus })
    notify(`选题状态已更新为「${TOPIC_STATUS_META[nextStatus]?.label || nextStatus}」`, 'success')
  } catch (err) {
    t.status = prevStatus
    notify(err instanceof Error ? err.message : '更新选题状态失败', 'error')
  } finally {
    updatingTopicStatusId.value = null
  }
}

async function handleSaveTopic() {
  const ch = selectedChannel.value
  if (!ch) return
  if (!topicForm.title.trim()) {
    notify('请填写选题标题', 'warning')
    return
  }
  saving.value = true
  try {
    if (editingTopicId.value) {
      await updateChannelTopic(ch.id, editingTopicId.value, { ...topicForm })
      notify('选题已更新', 'success')
    } else {
      await createChannelTopic(ch.id, { ...topicForm })
      notify('选题已新增', 'success')
    }
    closeDialog(topicDialog.value)
    await loadAll(true)
  } catch (err) {
    notify(err instanceof Error ? err.message : '保存选题失败', 'error')
  } finally {
    saving.value = false
  }
}

async function handleDeleteTopic(t: ChannelTopicItem) {
  const ch = selectedChannel.value
  if (!ch) return
  const ok = await confirm(`确定要删除选题「${t.title}」吗？`)
  if (!ok) return
  try {
    await deleteChannelTopic(ch.id, t.id)
    notify('选题已删除', 'success')
    await loadAll(true)
  } catch (err) {
    notify(err instanceof Error ? err.message : '删除选题失败', 'error')
  }
}

function voiceOptionLabel(vp: VoiceProfile) {
  const parts = [vp.name]
  if (vp.tts_engine) parts.push(vp.tts_engine)
  if (vp.language) parts.push(vp.language)
  return parts.join(' · ')
}

onMounted(() => {
  void loadAll(false)
})
</script>

<template>
  <section class="channels-page taf-list-view">
    <header class="taf-view-heading">
      <div>
        <h1>频道管理</h1>
        <p>独立维护各频道的风格圣经、选题库、结构化提示词槽位与音色绑定，支撑本地 CLI 自动生成 Stage 1。</p>
      </div>
      <div class="taf-toolbar taf-header-toolbar">
        <input
          ref="importFileInput"
          type="file"
          accept=".json,application/json"
          class="sr-only-input"
          @change="handleImportFileSelected"
        />
        <button
          class="ch-btn secondary"
          type="button"
          :disabled="!channels.length"
          title="上传 .srt 字幕，使用本地 Codex CLI 手动测试 Stage 1 生成"
          @click="openStage1Test()"
        >
          <Play :size="15" aria-hidden="true" />
          <span>手动测试 Stage 1</span>
        </button>
        <button class="ch-btn secondary" type="button" @click="triggerImportFile">
          <Upload :size="15" aria-hidden="true" />
          <span>导入 JSON (v1/v2)</span>
        </button>
        <button class="ch-btn primary" type="button" @click="openCreateModal">
          <Plus :size="15" aria-hidden="true" />
          <span>新建频道</span>
        </button>
        <button
          class="ch-btn ghost icon-only"
          type="button"
          title="刷新频道列表"
          aria-label="刷新频道列表"
          :disabled="loading"
          @click="loadAll(true)"
        >
          <RefreshCw :size="15" :class="{ spin: loading }" aria-hidden="true" />
        </button>
      </div>
    </header>

    <div class="channels-workspace">
      <!-- Left: Channel List Panel -->
      <aside class="channel-sidebar-panel">
        <div class="sidebar-controls">
          <SearchField v-model="channelSearch" label="搜索频道" placeholder="搜索名称、代号或音色…" />
          <select
            v-model="channelReadyFilter"
            class="ch-select compact"
            aria-label="按就绪状态筛选频道"
          >
            <option value="all">全部频道 ({{ channels.length }})</option>
            <option value="ready">Stage 1 已就绪</option>
            <option value="missing">待补全分镜提示词</option>
          </select>
        </div>

        <div class="channel-list">
          <div v-if="!channels.length && !loading" class="empty-box">
            <p class="empty-title">暂无频道</p>
            <p class="muted">可点击右上角「新建频道」或导入现有提示词分类 JSON。</p>
          </div>
          <div v-else-if="!filteredChannels.length" class="empty-box">
            <p class="empty-title">没有匹配的频道</p>
            <button
              class="ch-btn ghost sm"
              type="button"
              @click="channelSearch = ''; channelReadyFilter = 'all'"
            >
              清空筛选条件
            </button>
          </div>
          <button
            v-for="ch in filteredChannels"
            :key="ch.id"
            type="button"
            class="channel-card"
            :class="{ active: ch.id === selectedId }"
            :aria-current="ch.id === selectedId ? 'true' : undefined"
            @click="selectedId = ch.id"
          >
            <div class="channel-card-head">
              <strong class="channel-card-name">{{ ch.name }}</strong>
              <span v-if="ch.storyboard_prompt_ready" class="ch-badge ok">Stage 1 就绪</span>
              <span v-else class="ch-badge warn">缺分镜词</span>
            </div>
            <div class="channel-card-meta">
              <span class="truncate">{{ ch.voice_profile_name || '未绑定音色' }}</span>
              <span class="nowrap">{{ ch.prompts_count }} 提示词 · {{ ch.topics_count }} 选题</span>
            </div>
            <div v-if="ch.auto_trigger_stage1 || ch.auto_continue_deepseek" class="channel-card-flags">
              <span v-if="ch.auto_trigger_stage1" class="mini-tag">TTS后自动Stage1</span>
              <span v-if="ch.auto_continue_deepseek" class="mini-tag accent">自动继续DeepSeek</span>
            </div>
          </button>
        </div>
      </aside>

      <!-- Right: Channel Detail Workspace -->
      <section v-if="selectedChannel" class="channel-detail-panel">
        <div class="detail-topbar">
          <div class="detail-identity">
            <div class="detail-title-row">
              <h2>{{ selectedChannel.name }}</h2>
              <button
                type="button"
                class="code-copy-pill"
                :class="{ 'is-copied': copiedKey === `code:${selectedChannel.id}` }"
                title="点击复制频道代号"
                @click="copyText(selectedChannel.code, `code:${selectedChannel.id}`, '已复制频道代号')"
              >
                <code>{{ selectedChannel.code }}</code>
                <Check v-if="copiedKey === `code:${selectedChannel.id}`" :size="12" aria-hidden="true" />
                <Copy v-else :size="12" aria-hidden="true" />
              </button>
              <span v-if="selectedChannel.display_title" class="detail-display-title">
                {{ selectedChannel.display_title }}
              </span>
            </div>
            <div class="detail-pills">
              <span class="meta-pill">{{ formatLanguageShort(selectedChannel.language) }}</span>
              <span class="meta-pill">{{ selectedChannel.aspect_ratio }}</span>
              <span class="meta-pill">{{ selectedChannel.voice_profile_name || '未绑定音色' }}</span>
            </div>
          </div>

          <div class="detail-actions">
            <button class="ch-btn secondary" type="button" @click="publishing = { channel: selectedChannel.id }">发布套件与封面</button>
            <button
              class="ch-btn secondary"
              type="button"
              :title="selectedChannel.storyboard_prompt_ready ? '上传 .srt 字幕，使用本地 Codex CLI 测试此频道的 Stage 1 生成' : '请先在「结构化提示词」中配置并启用分镜头策划提示词'"
              @click="openStage1Test(selectedChannel.id)"
            >
              <Play :size="14" aria-hidden="true" />
              <span>测试 Stage 1</span>
            </button>
            <button
              class="ch-btn secondary"
              type="button"
              :disabled="exporting"
              @click="handleExportChannel"
            >
              <RefreshCw v-if="exporting" :size="14" class="spin" aria-hidden="true" />
              <Download v-else :size="14" aria-hidden="true" />
              <span>{{ exporting ? '导出中…' : '导出 v2 频道包' }}</span>
            </button>
            <button
              class="ch-btn danger-ghost"
              type="button"
              :disabled="deletingChannel"
              @click="handleDeleteChannel"
            >
              <Trash2 :size="14" aria-hidden="true" />
              <span>{{ deletingChannel ? '删除中…' : '删除频道' }}</span>
            </button>
          </div>
        </div>

        <nav class="taf-list-tabs detail-tabs" role="tablist" aria-label="频道配置分组">
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'settings'"
            @click="activeTab = 'settings'"
          >
            <Sliders :size="14" aria-hidden="true" /> 基础与自动化
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'assets'"
            @click="activeTab = 'assets'"
          >
            <FolderOpen :size="14" aria-hidden="true" /> 频道资产
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'prompts'"
            @click="activeTab = 'prompts'"
          >
            <Sparkles :size="14" aria-hidden="true" /> 结构化提示词
            <span>{{ prompts.length }}</span>
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="activeTab === 'topics'"
            @click="activeTab = 'topics'"
          >
            <ListTodo :size="14" aria-hidden="true" /> 选题库
            <span>{{ topics.length }}</span>
          </button>
        </nav>

        <div class="detail-scroll-body">
          <!-- Tab 1: Basic & Automation Settings -->
          <div v-if="activeTab === 'settings'" class="tab-panel settings-panel">
            <section class="section-card">
              <div class="section-card-head">
                <h3>基础档案</h3>
                <p class="muted">频道标识、语种画幅及默认绑定音色。</p>
              </div>
              <div class="form-grid">
                <label class="field">
                  <span class="field-label">频道名称 <em>*</em></span>
                  <input v-model="form.name" class="ch-input" type="text" placeholder="例如：哲学1" />
                </label>
                <label class="field">
                  <span class="field-label">频道英文代号</span>
                  <input v-model="form.code" class="ch-input mono" type="text" placeholder="例如：the-quiet-citadel" />
                </label>
                <label class="field">
                  <span class="field-label">对外频道名称</span>
                  <input v-model="form.display_title" class="ch-input" type="text" placeholder="例如：The Quiet Citadel" />
                </label>
                <label class="field">
                  <span class="field-label">默认语种</span>
                  <select v-model="form.language" class="ch-select">
                    <option v-for="opt in languageOptions" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">默认画幅</span>
                  <select v-model="form.aspect_ratio" class="ch-select">
                    <option v-for="opt in aspectRatioOptions" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">绑定主音色（允许多频道共用）</span>
                  <select v-model="form.voice_profile_id" class="ch-select">
                    <option value="">-- 不绑定 --</option>
                    <option v-for="vp in voices" :key="vp.id" :value="vp.id">
                      {{ voiceOptionLabel(vp) }}
                    </option>
                  </select>
                  <small v-if="selectedChannel.shared_voice_channel_count > 1" class="hint-warn">
                    当前音色已被 {{ selectedChannel.shared_voice_channel_count }} 个频道共用，创建配音时建议明确选择所属频道。
                  </small>
                </label>
              </div>

              <label class="field full-row">
                <span class="field-label">频道简介</span>
                <textarea
                  v-model="form.description"
                  class="ch-textarea"
                  rows="2"
                  placeholder="频道定位、视觉风格或受众备注"
                />
              </label>
            </section>

            <section class="section-card">
              <div class="section-card-head">
                <h3>本地 CLI 与 Stage 1 → DeepSeek 自动化策略</h3>
                <p class="muted">配置本频道从配音 SRT 到分镜表导入的默认流水线行为。</p>
              </div>

              <div class="form-grid">
                <label class="field">
                  <span class="field-label">Stage 1 本地 CLI 执行器</span>
                  <select v-model="form.cli_provider" class="ch-select">
                    <option v-for="opt in CHANNEL_CLI_PROVIDER_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">DeepSeek 默认路由</span>
                  <select v-model="form.routing_mode" class="ch-select">
                    <option v-for="opt in STORYBOARD_ROUTING_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">DeepSeek 执行时机</span>
                  <select v-model="form.execution_mode" class="ch-select">
                    <option v-for="opt in STORYBOARD_EXECUTION_OPTIONS" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="field-label">每批镜头数 (batch_size)</span>
                  <select v-model.number="form.batch_size" class="ch-select">
                    <option v-for="opt in batchSizeOptions" :key="opt.value" :value="opt.value">
                      {{ opt.label }}
                    </option>
                  </select>
                </label>
              </div>

              <details class="advanced-params">
                <summary>
                  <ChevronRight :size="15" class="chevron" aria-hidden="true" />
                  <span>高级参数</span>
                  <small class="advanced-summary-meta">
                    并发 {{ form.concurrency }} · 最大修复 {{ form.max_repair_rounds }} 轮
                  </small>
                </summary>
                <div class="advanced-params-body form-grid">
                  <label class="field">
                    <span class="field-label">并发批次数 (concurrency)</span>
                    <select v-model.number="form.concurrency" class="ch-select">
                      <option v-for="opt in concurrencyOptions" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </option>
                    </select>
                  </label>
                  <label class="field">
                    <span class="field-label">QA 最大自动修复轮次 (max_repair_rounds)</span>
                    <select v-model.number="form.max_repair_rounds" class="ch-select">
                      <option v-for="opt in repairRoundOptions" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </option>
                    </select>
                  </label>
                </div>
              </details>

              <div class="switch-group">
                <label class="switch-card" :class="{ 'is-on': form.auto_trigger_stage1 }">
                  <div class="switch-copy">
                    <strong>TTS 配音与 SRT 字幕完成后自动生成 Stage 1</strong>
                    <p>开启后，归属本频道的配音任务一旦生成 SRT，将自动调用本地 CLI 生成 <code>stage1_master.json</code>。</p>
                  </div>
                  <span class="switch-control">
                    <input v-model="form.auto_trigger_stage1" type="checkbox" role="switch" />
                    <span class="switch-track" aria-hidden="true" />
                  </span>
                </label>

                <label class="switch-card" :class="{ 'is-on': form.auto_continue_deepseek }">
                  <div class="switch-copy">
                    <strong>Stage 1 校验通过后自动继续进入 DeepSeek 生成</strong>
                    <p>关闭时，Stage 1 完成后会停在「待确认」状态，便于先预览或下载 JSON 再手动放行 DeepSeek。</p>
                  </div>
                  <span class="switch-control">
                    <input v-model="form.auto_continue_deepseek" type="checkbox" role="switch" />
                    <span class="switch-track" aria-hidden="true" />
                  </span>
                </label>

                <label class="switch-card" :class="{ 'is-on': form.auto_import }">
                  <div class="switch-copy">
                    <strong>DeepSeek 生成完成且 QA 无错时自动导入分镜管理</strong>
                    <p>自动将组装好的 8 表 Excel 导入「分镜管理」并关联配音任务。</p>
                  </div>
                  <span class="switch-control">
                    <input v-model="form.auto_import" type="checkbox" role="switch" />
                    <span class="switch-track" aria-hidden="true" />
                  </span>
                </label>
              </div>
            </section>

            <div class="settings-footer-bar">
              <small class="dirty-status" :class="{ 'is-dirty': isSettingsDirty }">
                {{ isSettingsDirty ? '有未保存的更改' : '所有更改已保存' }}
              </small>
              <div class="footer-actions">
                <button
                  v-if="isSettingsDirty"
                  class="ch-btn ghost"
                  type="button"
                  :disabled="saving"
                  @click="handleResetSettings"
                >
                  <RotateCcw :size="14" aria-hidden="true" />
                  <span>撤销修改</span>
                </button>
                <button
                  class="ch-btn primary"
                  type="button"
                  :disabled="saving || !isSettingsDirty"
                  @click="handleSaveChannel"
                >
                  <RefreshCw v-if="saving" :size="15" class="spin" aria-hidden="true" />
                  <Save v-else :size="15" aria-hidden="true" />
                  <span>{{ saving ? '保存中…' : '保存频道设置' }}</span>
                </button>
              </div>
            </div>
          </div>

          <!-- Tab 2: Channel Assets -->
          <div v-if="activeTab === 'assets'" class="tab-panel">
            <div class="asset-cards">
              <article class="asset-card">
                <div class="asset-head">
                  <span class="asset-icon"><FileText :size="18" aria-hidden="true" /></span>
                  <div>
                    <h4>频道风格圣经 (Style Bible)</h4>
                    <p class="muted">支持 .txt / .md / .json，供大纲、剧本、发布套件及可选 Stage 1 引用。</p>
                  </div>
                </div>
                <div class="asset-status">
                  <span v-if="selectedChannel.has_style_bible" class="ch-badge ok">
                    <CheckCircle2 :size="13" aria-hidden="true" /> {{ selectedChannel.style_bible_filename }}
                  </span>
                  <span v-else class="ch-badge neutral">尚未上传</span>
                </div>
                <div class="asset-actions">
                  <label class="ch-btn secondary file-btn" :class="{ 'is-disabled': uploadingAsset === 'style_bible' }">
                    <RefreshCw v-if="uploadingAsset === 'style_bible'" :size="14" class="spin" aria-hidden="true" />
                    <Upload v-else :size="14" aria-hidden="true" />
                    <span>{{ uploadingAsset === 'style_bible' ? '上传中…' : selectedChannel.has_style_bible ? '替换文件' : '上传风格圣经' }}</span>
                    <input
                      type="file"
                      accept=".txt,.md,.json"
                      :disabled="uploadingAsset !== null"
                      @change="handleUploadAsset('style_bible', $event)"
                    />
                  </label>
                  <button
                    v-if="selectedChannel.has_style_bible"
                    class="ch-btn ghost"
                    type="button"
                    @click="handlePreviewAsset('style_bible')"
                  >
                    <Eye :size="14" aria-hidden="true" />
                    <span>预览</span>
                  </button>
                  <a
                    v-if="selectedChannel.has_style_bible"
                    class="ch-btn ghost"
                    :href="channelAssetDownloadUrl(selectedChannel.id, 'style_bible')"
                    target="_blank"
                  >
                    <Download :size="14" aria-hidden="true" />
                    <span>下载</span>
                  </a>
                  <button
                    v-if="selectedChannel.has_style_bible"
                    class="ch-btn danger-ghost ml-auto"
                    type="button"
                    @click="handleDeleteAsset('style_bible')"
                  >
                    <Trash2 :size="14" aria-hidden="true" />
                    <span>移除</span>
                  </button>
                </div>
              </article>

              <article class="asset-card">
                <div class="asset-head">
                  <span class="asset-icon"><FileSpreadsheet :size="18" aria-hidden="true" /></span>
                  <div>
                    <h4>频道专属 8 表分镜模板 (.xlsx)</h4>
                    <p class="muted">留空时自动使用系统内置的 TubeAiFolw 8 表分镜模板。</p>
                  </div>
                </div>
                <div class="asset-status">
                  <span v-if="selectedChannel.has_template_xlsx" class="ch-badge ok">
                    <CheckCircle2 :size="13" aria-hidden="true" /> {{ selectedChannel.template_xlsx_filename }}
                  </span>
                  <span v-else class="ch-badge neutral">使用系统默认模板</span>
                </div>
                <div class="asset-actions">
                  <label class="ch-btn secondary file-btn" :class="{ 'is-disabled': uploadingAsset === 'template_xlsx' }">
                    <RefreshCw v-if="uploadingAsset === 'template_xlsx'" :size="14" class="spin" aria-hidden="true" />
                    <Upload v-else :size="14" aria-hidden="true" />
                    <span>{{ uploadingAsset === 'template_xlsx' ? '上传中…' : selectedChannel.has_template_xlsx ? '替换模板' : '上传自定义模板' }}</span>
                    <input
                      type="file"
                      accept=".xlsx"
                      :disabled="uploadingAsset !== null"
                      @change="handleUploadAsset('template_xlsx', $event)"
                    />
                  </label>
                  <a
                    v-if="selectedChannel.has_template_xlsx"
                    class="ch-btn ghost"
                    :href="channelAssetDownloadUrl(selectedChannel.id, 'template_xlsx')"
                    target="_blank"
                  >
                    <Download :size="14" aria-hidden="true" />
                    <span>下载</span>
                  </a>
                  <button
                    v-if="selectedChannel.has_template_xlsx"
                    class="ch-btn danger-ghost ml-auto"
                    type="button"
                    @click="handleDeleteAsset('template_xlsx')"
                  >
                    <RotateCcw :size="14" aria-hidden="true" />
                    <span>恢复默认</span>
                  </button>
                </div>
              </article>

              <article class="asset-card">
                <div class="asset-head">
                  <span class="asset-icon"><ListTodo :size="18" aria-hidden="true" /></span>
                  <div>
                    <h4>选题库源文件（可选托管）</h4>
                    <p class="muted">支持 .xlsx / .csv / .md / .txt / .json，方便随频道统一归档。</p>
                  </div>
                </div>
                <div class="asset-status">
                  <span v-if="selectedChannel.has_topic_file" class="ch-badge ok">
                    <CheckCircle2 :size="13" aria-hidden="true" /> {{ selectedChannel.topic_file_filename }}
                  </span>
                  <span v-else class="ch-badge neutral">尚未上传</span>
                </div>
                <div class="asset-actions">
                  <label class="ch-btn secondary file-btn" :class="{ 'is-disabled': uploadingAsset === 'topic_file' }">
                    <RefreshCw v-if="uploadingAsset === 'topic_file'" :size="14" class="spin" aria-hidden="true" />
                    <Upload v-else :size="14" aria-hidden="true" />
                    <span>{{ uploadingAsset === 'topic_file' ? '上传中…' : selectedChannel.has_topic_file ? '替换文件' : '上传选题文件' }}</span>
                    <input
                      type="file"
                      accept=".xlsx,.csv,.md,.txt,.json"
                      :disabled="uploadingAsset !== null"
                      @change="handleUploadAsset('topic_file', $event)"
                    />
                  </label>
                  <a
                    v-if="selectedChannel.has_topic_file"
                    class="ch-btn ghost"
                    :href="channelAssetDownloadUrl(selectedChannel.id, 'topic_file')"
                    target="_blank"
                  >
                    <Download :size="14" aria-hidden="true" />
                    <span>下载</span>
                  </a>
                  <button
                    v-if="selectedChannel.has_topic_file"
                    class="ch-btn danger-ghost ml-auto"
                    type="button"
                    @click="handleDeleteAsset('topic_file')"
                  >
                    <Trash2 :size="14" aria-hidden="true" />
                    <span>移除</span>
                  </button>
                </div>
              </article>
            </div>
          </div>

          <!-- Tab 3: Structured Prompts -->
          <div v-if="activeTab === 'prompts'" class="tab-panel">
            <div class="panel-toolbar">
              <p class="muted toolbar-desc">
                系统按标准角色 <code>role</code> 抓取提示词。其中 <strong>分镜头策划 (storyboard_stage1)</strong> 用于本地 CLI 自动生成 <code>stage1_master.json</code>。
              </p>
              <div class="toolbar-controls">
                <select v-model="promptRoleFilter" class="ch-select compact" aria-label="按角色筛选提示词">
                  <option value="all">全部角色 ({{ prompts.length }})</option>
                  <option v-for="r in meta.prompt_roles" :key="r.value" :value="r.value">
                    {{ r.label }}
                  </option>
                </select>
                <button class="ch-btn primary" type="button" @click="openCreatePrompt">
                  <Plus :size="14" aria-hidden="true" />
                  <span>新增提示词</span>
                </button>
              </div>
            </div>

            <div v-if="!prompts.length" class="empty-box">
              <p class="empty-title">暂无结构化提示词</p>
              <p class="muted">点击「新增提示词」或顶部「导入 JSON (v1/v2)」批量导入。</p>
            </div>
            <div v-else-if="!filteredPrompts.length" class="empty-box">
              <p class="empty-title">当前角色下暂无提示词</p>
              <button class="ch-btn ghost sm" type="button" @click="promptRoleFilter = 'all'">
                显示全部角色
              </button>
            </div>

            <div v-else class="prompt-list">
              <article
                v-for="p in filteredPrompts"
                :key="p.id"
                class="prompt-card"
                :class="{ highlight: p.role === 'storyboard_stage1' && p.is_enabled, disabled: !p.is_enabled }"
              >
                <div class="prompt-card-head">
                  <div class="prompt-title-group">
                    <span class="role-badge" :class="{ primary: p.role === 'storyboard_stage1' }">
                      {{ roleLabelMap[p.role] || p.role }}
                    </span>
                    <strong>{{ p.title }}</strong>
                    <span v-if="!p.is_enabled" class="ch-badge neutral">已停用</span>
                  </div>
                  <div class="item-actions">
                    <button
                      class="ch-btn ghost sm"
                      :class="{ 'is-copied': copiedKey === `prompt:${p.id}` }"
                      type="button"
                      title="复制提示词正文"
                      @click="copyText(p.content, `prompt:${p.id}`, `已复制「${p.title}」正文`)"
                    >
                      <Check v-if="copiedKey === `prompt:${p.id}`" :size="13" aria-hidden="true" />
                      <Copy v-else :size="13" aria-hidden="true" />
                      <span>{{ copiedKey === `prompt:${p.id}` ? '已复制' : '复制' }}</span>
                    </button>
                    <button
                      class="ch-btn ghost sm"
                      type="button"
                      :disabled="togglingPromptId === p.id"
                      :title="p.is_enabled ? '停用此提示词' : '启用此提示词'"
                      @click="handleTogglePromptEnabled(p)"
                    >
                      <Power :size="13" aria-hidden="true" />
                      <span>{{ p.is_enabled ? '停用' : '启用' }}</span>
                    </button>
                    <button class="ch-btn ghost sm" type="button" @click="openEditPrompt(p)">
                      <Pencil :size="13" aria-hidden="true" />
                      <span>编辑</span>
                    </button>
                    <button class="ch-btn danger-ghost sm" type="button" @click="handleDeletePrompt(p)">
                      <Trash2 :size="13" aria-hidden="true" />
                      <span>删除</span>
                    </button>
                  </div>
                </div>
                <p v-if="p.usage_notes" class="prompt-notes">{{ p.usage_notes }}</p>
                <div class="prompt-meta">
                  <span>角色：<code>{{ p.role }}</code></span>
                  <span>契约：<strong>{{ OUTPUT_CONTRACT_SHORT_LABELS[p.output_contract] || p.output_contract }}</strong></span>
                  <span>长度：{{ p.content.length.toLocaleString() }} 字符</span>
                  <div v-if="p.required_inputs.length" class="inline-chips">
                    <span v-for="inp in p.required_inputs" :key="inp" class="input-chip readonly">
                      {{ inp }}
                    </span>
                  </div>
                </div>
              </article>
            </div>
          </div>

          <!-- Tab 4: Topics -->
          <div v-if="activeTab === 'topics'" class="tab-panel">
            <div class="panel-toolbar">
              <div class="toolbar-controls stretch">
                <SearchField v-model="topicSearch" label="搜索选题" placeholder="搜索期号、标题、关键词…" />
                <select v-model="topicStatusFilter" class="ch-select compact" aria-label="按状态筛选选题">
                  <option value="all">全部状态 ({{ topics.length }})</option>
                  <option v-for="st in meta.topic_statuses" :key="st" :value="st">
                    {{ TOPIC_STATUS_META[st]?.label || st }}
                  </option>
                </select>
              </div>
              <button class="ch-btn primary" type="button" @click="openCreateTopic">
                <Plus :size="14" aria-hidden="true" />
                <span>新增选题</span>
              </button>
            </div>

            <div v-if="!topics.length" class="empty-box">
              <p class="empty-title">暂无选题记录</p>
              <p class="muted">维护本频道单集选题（期号、标题、Target Keyword、Core Angle 与 9-Beat 大纲）。</p>
            </div>
            <div v-else-if="!filteredTopics.length" class="empty-box">
              <p class="empty-title">没有匹配的选题</p>
              <button
                class="ch-btn ghost sm"
                type="button"
                @click="topicSearch = ''; topicStatusFilter = 'all'"
              >
                清空筛选条件
              </button>
            </div>

            <div v-else class="topic-list">
              <article v-for="t in filteredTopics" :key="t.id" class="topic-card">
                <div class="topic-head">
                  <div class="topic-title-group">
                    <span v-if="t.episode_code" class="code-pill">{{ t.episode_code }}</span>
                    <strong>{{ t.title }}</strong>
                  </div>
                  <div class="item-actions">
                    <select
                      class="status-select"
                      :data-tone="TOPIC_STATUS_META[t.status]?.tone || 'neutral'"
                      :value="t.status"
                      :disabled="updatingTopicStatusId === t.id"
                      :aria-label="`修改选题「${t.title}」状态`"
                      @change="handleInlineTopicStatusChange(t, $event)"
                    >
                      <option v-for="st in meta.topic_statuses" :key="st" :value="st">
                        {{ TOPIC_STATUS_META[st]?.label || st }}
                      </option>
                    </select>
                    <button class="ch-btn ghost sm" type="button" @click="openEditTopic(t)">
                      <Pencil :size="13" aria-hidden="true" />
                      <span>编辑</span>
                    </button>
                    <button class="ch-btn danger-ghost sm" type="button" @click="handleDeleteTopic(t)">
                      <Trash2 :size="13" aria-hidden="true" />
                      <span>删除</span>
                    </button>
                  </div>
                </div>
                <p v-if="t.target_keyword" class="muted topic-kw">关键词：{{ t.target_keyword }}</p>
                <p v-if="t.core_angle" class="topic-angle">{{ t.core_angle }}</p>
              </article>
            </div>
          </div>
        </div>
      </section>

      <section v-else class="channel-detail-panel channel-empty-main">
        <div class="empty-box">
          <p class="empty-title">尚未选择频道</p>
          <p class="muted">请从左侧选择一个频道，或点击右上角「新建频道」/「导入 JSON」。</p>
        </div>
      </section>
    </div>

    <!-- Dialog: Create Channel -->
    <dialog
      ref="createDialog"
      class="ch-dialog"
      aria-labelledby="create-channel-title"
      @cancel.prevent="closeDialog(createDialog, saving)"
      @click="onBackdropClick($event, createDialog, saving)"
    >
      <header class="ch-dialog-header">
        <div>
          <h3 id="create-channel-title">新建频道</h3>
          <p class="muted">创建独立频道档案，后续可补充风格圣经与提示词槽位。</p>
        </div>
        <button
          class="ch-btn ghost icon-only sm"
          type="button"
          aria-label="关闭"
          :disabled="saving"
          @click="closeDialog(createDialog, saving)"
        >
          <X :size="16" aria-hidden="true" />
        </button>
      </header>
      <div class="ch-dialog-body">
        <label class="field">
          <span class="field-label">频道名称 <em>*</em></span>
          <input
            ref="newChannelNameInput"
            v-model="newChannelName"
            class="ch-input"
            type="text"
            placeholder="例如：哲学1"
            @keydown.enter="handleCreateChannel"
          />
        </label>
        <label class="field">
          <span class="field-label">对外名称（可选）</span>
          <input
            v-model="newChannelDisplayTitle"
            class="ch-input"
            type="text"
            placeholder="例如：The Quiet Citadel"
          />
        </label>
        <div class="form-grid">
          <label class="field">
            <span class="field-label">默认语种</span>
            <select v-model="newChannelLanguage" class="ch-select">
              <option v-for="opt in CHANNEL_LANGUAGE_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">默认画幅</span>
            <select v-model="newChannelAspectRatio" class="ch-select">
              <option v-for="opt in CHANNEL_ASPECT_RATIO_OPTIONS" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </label>
        </div>
        <label class="field">
          <span class="field-label">绑定音色（可选）</span>
          <select v-model="newChannelVoiceId" class="ch-select">
            <option value="">-- 暂不绑定 --</option>
            <option v-for="vp in voices" :key="vp.id" :value="vp.id">
              {{ voiceOptionLabel(vp) }}
            </option>
          </select>
        </label>
      </div>
      <footer class="ch-dialog-footer">
        <button class="ch-btn ghost" type="button" :disabled="saving" @click="closeDialog(createDialog, saving)">
          取消
        </button>
        <button class="ch-btn primary" type="button" :disabled="saving" @click="handleCreateChannel">
          <RefreshCw v-if="saving" :size="14" class="spin" aria-hidden="true" />
          <span>{{ saving ? '创建中…' : '创建频道' }}</span>
        </button>
      </footer>
    </dialog>

    <!-- Dialog: Import Preview (v1 / v2) -->
    <dialog
      ref="importDialog"
      class="ch-dialog wide"
      aria-labelledby="import-channel-title"
      @cancel.prevent="closeDialog(importDialog, importing)"
      @click="onBackdropClick($event, importDialog, importing)"
    >
      <template v-if="importPreview">
        <header class="ch-dialog-header">
          <div>
            <h3 id="import-channel-title">
              导入预览（{{ importPreview.source_format === 'prompt_categories_v1' ? '旧版分类 JSON 自动标准化' : '标准 v2 频道包' }}）
            </h3>
            <p class="muted">导入前可按需微调每条提示词的标准角色与输出契约。</p>
          </div>
          <button
            class="ch-btn ghost icon-only sm"
            type="button"
            aria-label="关闭"
            :disabled="importing"
            @click="closeDialog(importDialog, importing)"
          >
            <X :size="16" aria-hidden="true" />
          </button>
        </header>
        <div class="ch-dialog-body">
          <div class="import-options">
            <label class="field">
              <span class="field-label">导入目标</span>
              <select v-model="importTargetChannelId" class="ch-select">
                <option value="">新建独立频道</option>
                <option v-for="ch in channels" :key="ch.id" :value="ch.id">
                  导入到已有频道：{{ ch.name }}
                </option>
              </select>
            </label>
            <label v-if="importTargetChannelId" class="switch-card compact" :class="{ 'is-on': importReplacePrompts }">
              <div class="switch-copy">
                <strong>覆盖该频道原有提示词</strong>
                <p>关闭时将追加保留现有提示词。</p>
              </div>
              <span class="switch-control">
                <input v-model="importReplacePrompts" type="checkbox" role="switch" />
                <span class="switch-track" aria-hidden="true" />
              </span>
            </label>
          </div>
          <div v-for="(ch, ci) in importPreview.channels" :key="ci" class="import-channel-block">
            <h4>频道：{{ ch.name }}（{{ ch.prompts.length }} 条提示词）</h4>
            <table class="mini-table">
              <thead>
                <tr>
                  <th>提示词标题</th>
                  <th>标准角色 (role)</th>
                  <th>输出契约</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(p, pi) in ch.prompts" :key="pi">
                  <td class="import-prompt-title">{{ p.title }}</td>
                  <td>
                    <select v-model="p.role" class="ch-select compact">
                      <option v-for="r in meta.prompt_roles" :key="r.value" :value="r.value">
                        {{ r.label }} ({{ r.value }})
                      </option>
                    </select>
                  </td>
                  <td>
                    <select v-model="p.output_contract" class="ch-select compact">
                      <option v-for="opt in outputContractOptions" :key="opt.value" :value="opt.value">
                        {{ opt.label }}
                      </option>
                    </select>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <footer class="ch-dialog-footer">
          <button class="ch-btn ghost" type="button" :disabled="importing" @click="closeDialog(importDialog, importing)">
            取消
          </button>
          <button class="ch-btn primary" type="button" :disabled="importing" @click="handleConfirmImport">
            <RefreshCw v-if="importing" :size="14" class="spin" aria-hidden="true" />
            <span>{{ importing ? '导入中…' : '确认导入' }}</span>
          </button>
        </footer>
      </template>
    </dialog>

    <!-- Dialog: Prompt Editor -->
    <dialog
      ref="promptDialog"
      class="ch-dialog wide"
      aria-labelledby="prompt-editor-title"
      @cancel.prevent="closeDialog(promptDialog, saving)"
      @click="onBackdropClick($event, promptDialog, saving)"
    >
      <header class="ch-dialog-header">
        <div>
          <h3 id="prompt-editor-title">{{ editingPromptId ? '编辑频道提示词' : '新增频道提示词' }}</h3>
          <p class="muted">同频道同标准角色仅保留一条启用，新增时切换角色会自动推荐契约与依赖。</p>
        </div>
        <button
          class="ch-btn ghost icon-only sm"
          type="button"
          aria-label="关闭"
          :disabled="saving"
          @click="closeDialog(promptDialog, saving)"
        >
          <X :size="16" aria-hidden="true" />
        </button>
      </header>
      <div class="ch-dialog-body">
        <div class="form-grid">
          <label class="field">
            <span class="field-label">标准角色 (role) <em>*</em></span>
            <select v-model="promptForm.role" class="ch-select" @change="onPromptRoleChange">
              <option v-for="r in meta.prompt_roles" :key="r.value" :value="r.value">
                {{ r.label }} ({{ r.value }})
              </option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">提示词名称 <em>*</em></span>
            <input v-model="promptForm.title" class="ch-input" type="text" placeholder="例如：分镜头策划" />
          </label>
          <label class="field">
            <span class="field-label">输出契约</span>
            <select v-model="promptForm.output_contract" class="ch-select">
              <option v-for="opt in outputContractOptions" :key="opt.value" :value="opt.value">
                {{ opt.label }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="field-label">启用状态</span>
            <div class="inline-switch-box">
              <span>{{ promptForm.is_enabled ? '已启用' : '已停用' }}</span>
              <span class="switch-control">
                <input v-model="promptForm.is_enabled" type="checkbox" role="switch" />
                <span class="switch-track" aria-hidden="true" />
              </span>
            </div>
          </label>
        </div>

        <div class="field">
          <span class="field-label">依赖输入 (required_inputs)</span>
          <div class="chips-editor">
            <div v-if="promptForm.required_inputs.length" class="chips-list">
              <span v-for="item in promptForm.required_inputs" :key="item" class="input-chip">
                <span>{{ REQUIRED_INPUT_LABELS[item] || item }}</span>
                <button
                  type="button"
                  class="chip-remove"
                  :aria-label="`移除依赖 ${item}`"
                  @click="removeRequiredInput(item)"
                >
                  <X :size="12" aria-hidden="true" />
                </button>
              </span>
            </div>
            <p v-else class="muted chips-empty">未选择任何前置依赖，可从下方下拉添加。</p>
            <small v-if="promptForm.role === 'thumbnail_gen'" class="muted">
              封面创意来自发布套件中的封面设计方案。确认方案后，系统会自动传给生图 CLI，无需上传文件。
            </small>
            <div class="chips-adder">
              <select
                class="ch-select compact"
                aria-label="选择预设依赖输入"
                @change="addRequiredInputFromPreset"
              >
                <option value="">+ 选择预设依赖输入…</option>
                <option
                  v-for="opt in REQUIRED_INPUT_PRESETS"
                  :key="opt.value"
                  :value="opt.value"
                  :disabled="promptForm.required_inputs.includes(opt.value)"
                >
                  {{ opt.label }}{{ promptForm.required_inputs.includes(opt.value) ? '（已选）' : '' }}
                </option>
              </select>
              <div class="custom-chip-input">
                <input
                  v-model="customInputDraft"
                  class="ch-input compact"
                  type="text"
                  placeholder="或输入自定义 key 后回车…"
                  @keydown.enter.prevent="addCustomRequiredInput"
                />
                <button
                  class="ch-btn secondary sm"
                  type="button"
                  :disabled="!customInputDraft.trim()"
                  @click="addCustomRequiredInput"
                >
                  添加
                </button>
              </div>
            </div>
          </div>
        </div>

        <label class="field">
          <span class="field-label">使用说明</span>
          <input v-model="promptForm.usage_notes" class="ch-input" type="text" placeholder="可选，说明适用阶段或注意事项" />
        </label>

        <label class="field">
          <span class="field-label-row">
            <span class="field-label">提示词正文 <em>*</em></span>
            <small class="muted">{{ promptForm.content.length.toLocaleString() }} 字符</small>
          </span>
          <textarea v-model="promptForm.content" class="ch-textarea mono" rows="11" />
        </label>
      </div>
      <footer class="ch-dialog-footer">
        <button class="ch-btn ghost" type="button" :disabled="saving" @click="closeDialog(promptDialog, saving)">
          取消
        </button>
        <button class="ch-btn primary" type="button" :disabled="saving" @click="handleSavePrompt">
          <RefreshCw v-if="saving" :size="14" class="spin" aria-hidden="true" />
          <span>{{ saving ? '保存中…' : '保存提示词' }}</span>
        </button>
      </footer>
    </dialog>

    <!-- Dialog: Topic Editor -->
    <dialog
      ref="topicDialog"
      class="ch-dialog wide"
      aria-labelledby="topic-editor-title"
      @cancel.prevent="closeDialog(topicDialog, saving)"
      @click="onBackdropClick($event, topicDialog, saving)"
    >
      <header class="ch-dialog-header">
        <div>
          <h3 id="topic-editor-title">{{ editingTopicId ? '编辑选题' : '新增选题' }}</h3>
          <p class="muted">记录单集期号、关键词、核心切入点与大纲。</p>
        </div>
        <button
          class="ch-btn ghost icon-only sm"
          type="button"
          aria-label="关闭"
          :disabled="saving"
          @click="closeDialog(topicDialog, saving)"
        >
          <X :size="16" aria-hidden="true" />
        </button>
      </header>
      <div class="ch-dialog-body">
        <div class="form-grid">
          <label class="field">
            <span class="field-label">期号（如 EP01）</span>
            <input v-model="topicForm.episode_code" class="ch-input mono" type="text" placeholder="EP01" />
          </label>
          <label class="field">
            <span class="field-label">状态</span>
            <select v-model="topicForm.status" class="ch-select">
              <option v-for="st in meta.topic_statuses" :key="st" :value="st">
                {{ TOPIC_STATUS_META[st]?.label || st }}
              </option>
            </select>
          </label>
        </div>
        <label class="field">
          <span class="field-label">选题标题 <em>*</em></span>
          <input v-model="topicForm.title" class="ch-input" type="text" />
        </label>
        <label class="field">
          <span class="field-label">Target Keyword</span>
          <input v-model="topicForm.target_keyword" class="ch-input" type="text" />
        </label>
        <label class="field">
          <span class="field-label">Core Angle</span>
          <textarea v-model="topicForm.core_angle" class="ch-textarea" rows="2" />
        </label>
        <label class="field">
          <span class="field-label">Strategic / Audience Rationale</span>
          <textarea v-model="topicForm.rationale" class="ch-textarea" rows="2" />
        </label>
        <label class="field">
          <span class="field-label">Outline（如 9-Beat 大纲）</span>
          <textarea v-model="topicForm.outline_text" class="ch-textarea" rows="6" />
        </label>
      </div>
      <footer class="ch-dialog-footer">
        <button class="ch-btn ghost" type="button" :disabled="saving" @click="closeDialog(topicDialog, saving)">
          取消
        </button>
        <button class="ch-btn primary" type="button" :disabled="saving" @click="handleSaveTopic">
          <RefreshCw v-if="saving" :size="14" class="spin" aria-hidden="true" />
          <span>{{ saving ? '保存中…' : '保存选题' }}</span>
        </button>
      </footer>
    </dialog>

    <!-- Dialog: Asset Preview -->
    <dialog
      ref="assetPreviewDialog"
      class="ch-dialog wide"
      aria-labelledby="asset-preview-title"
      @cancel.prevent="closeAssetPreview"
      @click="onBackdropClick($event, assetPreviewDialog)"
    >
      <template v-if="assetPreviewModal && selectedChannel">
        <header class="ch-dialog-header">
          <div>
            <h3 id="asset-preview-title">{{ assetPreviewModal.filename }}</h3>
            <p v-if="assetPreviewModal.truncated" class="muted">内容较长，已截断前 200,000 字符展示。</p>
          </div>
          <button class="ch-btn ghost icon-only sm" type="button" aria-label="关闭" @click="closeAssetPreview">
            <X :size="16" aria-hidden="true" />
          </button>
        </header>
        <div class="ch-dialog-body">
          <pre class="asset-preview-pre">{{ assetPreviewModal.content }}</pre>
        </div>
        <footer class="ch-dialog-footer">
          <button
            class="ch-btn secondary"
            :class="{ 'is-copied': copiedKey === 'asset-preview' }"
            type="button"
            @click="copyText(assetPreviewModal.content, 'asset-preview', '已复制资产预览内容')"
          >
            <Check v-if="copiedKey === 'asset-preview'" :size="14" aria-hidden="true" />
            <Copy v-else :size="14" aria-hidden="true" />
            <span>{{ copiedKey === 'asset-preview' ? '已复制' : '复制内容' }}</span>
          </button>
          <a
            class="ch-btn secondary"
            :href="channelAssetDownloadUrl(selectedChannel.id, assetPreviewModal.kind)"
            target="_blank"
          >
            <Download :size="14" aria-hidden="true" />
            <span>下载原文件</span>
          </a>
          <button class="ch-btn primary" type="button" @click="closeAssetPreview">关闭</button>
        </footer>
      </template>
    </dialog>

    <Stage1ImportDrawer
      v-if="stage1TestOpen"
      :key="`channel-stage1-${stage1TestChannelId || 'default'}`"
      initial-mode="cli"
      initial-cli-source="srt"
      :initial-channel-id="stage1TestChannelId"
      @close="stage1TestOpen = false"
      @imported="book => handleStage1OpenBook(book.id)"
      @open-book="handleStage1OpenBook"
    />
  </section>
  <PublishingDialog v-if="publishing" v-bind="publishing" @close="publishing = undefined" />
</template>

<style scoped>
.channels-page {
  min-height: 0;
}

.sr-only-input {
  display: none;
}

.muted {
  color: var(--ink-soft);
  font-size: 13px;
  margin: 0;
}

.truncate {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nowrap {
  white-space: nowrap;
}

.ml-auto {
  margin-inline-start: auto;
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

/* Unified Button System */
.ch-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 36px;
  padding: 0 13px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  font-size: 13px;
  font-weight: 600;
  line-height: 1;
  text-decoration: none;
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
  transition:
    background-color 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease,
    box-shadow 0.15s ease,
    transform 0.1s ease;
}

.ch-btn.sm {
  min-height: 32px;
  padding: 0 10px;
  font-size: 12px;
}

.ch-btn.icon-only {
  width: 36px;
  padding: 0;
}

.ch-btn.icon-only.sm {
  width: 32px;
}

.ch-btn:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.ch-btn:active:not(:disabled):not(.is-disabled) {
  transform: translateY(1px) scale(0.99);
}

.ch-btn:disabled,
.ch-btn.is-disabled {
  opacity: 0.55;
  cursor: not-allowed;
  pointer-events: none;
}

.ch-btn.primary {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
}

.ch-btn.primary:hover:not(:disabled) {
  background: var(--primary-hover);
  border-color: var(--primary-hover);
  box-shadow: 0 3px 10px rgba(7, 91, 245, 0.22);
}

.ch-btn.secondary {
  background: var(--surface);
  border-color: var(--line-strong);
  color: var(--ink);
}

.ch-btn.secondary:hover:not(:disabled):not(.is-disabled) {
  background: var(--surface-soft);
  border-color: #9bb7e6;
  color: var(--primary);
}

.ch-btn.ghost {
  background: transparent;
  border-color: transparent;
  color: var(--ink-soft);
}

.ch-btn.ghost:hover:not(:disabled) {
  background: var(--surface-soft);
  color: var(--ink);
}

.ch-btn.ghost:active:not(:disabled) {
  background: #e8eef7;
}

.ch-btn.danger-ghost {
  background: transparent;
  border-color: transparent;
  color: var(--danger);
}

.ch-btn.danger-ghost:hover:not(:disabled) {
  background: #fef2f2;
  border-color: #fecaca;
  color: #b91c1c;
}

.ch-btn.danger-ghost:active:not(:disabled) {
  background: #fee2e2;
}

.ch-btn.is-copied {
  background: #ecfdf3;
  border-color: #abefc6;
  color: #067647;
}

/* Workspace Layout */
.channels-workspace {
  flex: 1 1 0;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(250px, 300px) minmax(0, 1fr);
  gap: 16px;
  align-items: stretch;
  overflow: hidden;
}

.channel-sidebar-panel,
.channel-detail-panel {
  min-width: 0;
  min-height: 0;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* Sidebar */
.sidebar-controls {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-bottom: 1px solid var(--line);
  background: var(--surface-soft);
}

.channel-list {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.channel-card {
  width: 100%;
  text-align: left;
  padding: 11px 12px;
  border-radius: var(--radius-md);
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
  transition:
    border-color 0.15s ease,
    background-color 0.15s ease,
    box-shadow 0.15s ease,
    transform 0.1s ease;
}

.channel-card:hover {
  border-color: #b7cef7;
  background: #fafcff;
  box-shadow: 0 2px 8px rgba(23, 32, 51, 0.05);
}

.channel-card:active {
  transform: scale(0.992);
}

.channel-card:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: -2px;
}

.channel-card.active {
  background: var(--primary-soft);
  border-color: #b4cdfc;
  box-shadow: inset 3px 0 0 var(--primary);
}

.channel-card.active .channel-card-name {
  color: var(--primary);
}

.channel-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.channel-card-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
}

.channel-card-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--ink-soft);
}

.channel-card-flags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.mini-tag {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  background: #e6efff;
  color: #164eae;
}

.mini-tag.accent {
  background: #e5f6ed;
  color: #146344;
}

/* Detail Workspace */
.detail-topbar {
  flex: none;
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  padding: 16px 20px 12px;
}

.detail-identity {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.detail-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.detail-title-row h2 {
  margin: 0;
  font-size: 19px;
  color: var(--ink);
  line-height: 1.25;
}

.detail-display-title {
  color: var(--ink-soft);
  font-size: 13px;
}

.code-copy-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 24px;
  padding: 2px 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--surface-soft);
  color: var(--ink-soft);
  font-size: 12px;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.code-copy-pill:hover {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-soft);
}

.code-copy-pill.is-copied {
  background: #ecfdf3;
  border-color: #abefc6;
  color: #067647;
}

.detail-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.meta-pill {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  color: var(--ink-soft);
}

.detail-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.detail-tabs {
  flex: none;
  padding-inline: 20px;
  border-bottom: 1px solid var(--line);
}

.detail-scroll-body {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 18px 20px 24px;
}

.channel-empty-main {
  justify-content: center;
  align-items: center;
  padding: 24px;
}

/* Form Controls */
.section-card {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
  padding: 16px 18px;
  margin-bottom: 16px;
}

.section-card-head {
  margin-bottom: 14px;
}

.section-card-head h3 {
  margin: 0 0 3px;
  font-size: 15px;
  color: var(--ink);
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
  margin-bottom: 12px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.field-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
}

.field-label em {
  color: var(--danger);
  font-style: normal;
}

.field-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.ch-input,
.ch-select,
.ch-textarea {
  width: 100%;
  min-width: 0;
  min-height: 38px;
  padding: 7px 11px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background-color: var(--surface);
  color: var(--ink);
  font-size: 13px;
  line-height: 1.45;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.ch-input.compact,
.ch-select.compact {
  min-height: 34px;
  padding-block: 5px;
  font-size: 12.5px;
}

.ch-input:hover:enabled,
.ch-textarea:hover:enabled {
  border-color: #93b4e5;
}

.ch-input:focus-visible,
.ch-textarea:focus-visible {
  outline: none;
  border-color: var(--primary);
  box-shadow: 0 0 0 3px var(--primary-soft);
}

.ch-textarea {
  resize: vertical;
}

.full-row {
  margin-bottom: 0;
}

.hint-warn {
  color: var(--warning);
  font-size: 12px;
}

/* Collapsible Advanced Parameters */
.advanced-params {
  margin: 4px 0 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface-soft);
  overflow: hidden;
}

.advanced-params > summary {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 10px 12px;
  cursor: pointer;
  list-style: none;
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  user-select: none;
  transition: background-color 0.15s ease;
}

.advanced-params > summary::-webkit-details-marker {
  display: none;
}

.advanced-params > summary:hover {
  background: #eff4fb;
}

.advanced-params > summary .chevron {
  color: var(--ink-soft);
  transition: transform 0.18s ease;
}

.advanced-params[open] > summary .chevron {
  transform: rotate(90deg);
}

.advanced-summary-meta {
  margin-inline-start: auto;
  color: var(--ink-soft);
  font-weight: 500;
  font-size: 12px;
}

.advanced-params-body {
  padding: 12px;
  margin-bottom: 0;
  border-top: 1px solid var(--line);
  background: var(--surface);
}

/* Modern Switch Cards */
.switch-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.switch-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  border: 1px solid var(--line);
  background: var(--surface-soft);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.switch-card:hover {
  border-color: #b7cef7;
  background: #f5f9ff;
}

.switch-card.is-on {
  border-color: #b4cdfc;
  background: var(--primary-soft);
}

.switch-card.compact {
  padding: 9px 12px;
}

.switch-copy {
  min-width: 0;
}

.switch-copy strong {
  display: block;
  font-size: 13px;
  color: var(--ink);
}

.switch-copy p {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--ink-soft);
  line-height: 1.45;
}

.switch-control {
  position: relative;
  flex: none;
  display: inline-flex;
  align-items: center;
}

.switch-control input {
  position: absolute;
  inset: 0;
  opacity: 0;
  margin: 0;
  cursor: pointer;
}

.switch-track {
  width: 40px;
  height: 22px;
  border-radius: 999px;
  background: #cbd5e1;
  position: relative;
  transition: background-color 0.18s ease;
}

.switch-track::after {
  content: '';
  position: absolute;
  top: 2px;
  left: 2px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.2);
  transition: transform 0.18s ease;
}

.switch-control input:checked + .switch-track {
  background: var(--primary);
}

.switch-control input:checked + .switch-track::after {
  transform: translateX(18px);
}

.switch-control input:focus-visible + .switch-track {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}

.inline-switch-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 38px;
  padding: 0 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--surface-soft);
  font-size: 13px;
  cursor: pointer;
}

/* Sticky Settings Save Bar */
.settings-footer-bar {
  position: sticky;
  bottom: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: rgba(255, 255, 255, 0.94);
  backdrop-filter: blur(8px);
  box-shadow: 0 4px 16px rgba(23, 32, 51, 0.06);
}

.dirty-status {
  font-size: 12.5px;
  color: var(--ink-soft);
}

.dirty-status.is-dirty {
  color: var(--warning);
  font-weight: 600;
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* Assets */
.asset-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 14px;
}

.asset-card {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.asset-card:hover {
  border-color: #c7d9fa;
  box-shadow: 0 3px 12px rgba(23, 32, 51, 0.05);
}

.asset-head {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.asset-icon {
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 9px;
  background: var(--primary-soft);
  color: var(--primary);
  display: grid;
  place-items: center;
}

.asset-head h4 {
  margin: 0 0 4px;
  font-size: 14px;
  color: var(--ink);
}

.asset-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  padding-top: 4px;
  border-top: 1px solid var(--line);
}

.file-btn {
  position: relative;
  overflow: hidden;
}

.file-btn input[type="file"] {
  position: absolute;
  inset: 0;
  opacity: 0;
  cursor: pointer;
}

/* Prompts & Topics */
.panel-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px 14px;
  margin-bottom: 14px;
}

.toolbar-desc {
  flex: 1 1 260px;
}

.toolbar-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.toolbar-controls.stretch {
  flex: 1 1 320px;
}

.toolbar-controls.stretch > .taf-search {
  flex: 1 1 200px;
  max-width: 320px;
}

.toolbar-controls > select {
  width: auto;
  min-width: 150px;
}

.prompt-list,
.topic-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.prompt-card,
.topic-card {
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
  padding: 13px 15px;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.prompt-card:hover,
.topic-card:hover {
  border-color: #c3d7fb;
  box-shadow: 0 2px 10px rgba(23, 32, 51, 0.045);
}

.prompt-card.highlight {
  border-color: #8ab4fc;
  background: #f7faff;
}

.prompt-card.disabled {
  opacity: 0.68;
  background: var(--surface-soft);
}

.prompt-card-head,
.topic-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.prompt-title-group,
.topic-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.item-actions {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.role-badge {
  font-size: 11px;
  font-weight: 650;
  padding: 2px 9px;
  border-radius: 999px;
  background: #eef2fa;
  color: #3a4c6b;
}

.role-badge.primary {
  background: var(--primary);
  color: #fff;
}

.prompt-notes {
  margin: 7px 0 0;
  font-size: 12.5px;
  color: var(--ink-soft);
  white-space: pre-wrap;
}

.prompt-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  font-size: 12px;
  color: var(--ink-soft);
  margin-top: 8px;
}

.code-pill {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  color: var(--ink);
}

.topic-kw {
  margin-top: 6px;
}

.topic-angle {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--ink);
  line-height: 1.5;
}

/* Inline Topic Status Select */
.status-select {
  width: auto;
  min-width: 96px;
  min-height: 30px;
  padding: 3px 28px 3px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  font-size: 12px;
  font-weight: 650;
  cursor: pointer;
}

.status-select[data-tone="neutral"] {
  background-color: #eef2fa;
  border-color: #d6dfee;
  color: #465775;
}

.status-select[data-tone="info"] {
  background-color: #e3f4fc;
  border-color: #bae3f7;
  color: #075987;
}

.status-select[data-tone="warning"] {
  background-color: #fff4da;
  border-color: #f6dc9c;
  color: #805500;
}

.status-select[data-tone="accent"] {
  background-color: #eaf2ff;
  border-color: #bfd7ff;
  color: #164eae;
}

.status-select[data-tone="success"] {
  background-color: #e5f6ed;
  border-color: #b3e8cc;
  color: #146344;
}

/* Badges */
.ch-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  font-weight: 650;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}

.ch-badge.ok {
  background: #e5f6ed;
  color: #146344;
}

.ch-badge.warn {
  background: #fff4da;
  color: #805500;
}

.ch-badge.neutral {
  background: #eef2fa;
  color: #465775;
}

/* Required Inputs Chips Editor */
.chips-editor {
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  padding: 10px;
  background: var(--surface-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.chips-list,
.inline-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chips-empty {
  font-size: 12px;
}

.input-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--primary-soft);
  border: 1px solid #c3d8ff;
  color: var(--primary);
  font-size: 12px;
  font-weight: 600;
}

.input-chip.readonly {
  padding: 1px 7px;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.chip-remove {
  display: inline-grid;
  place-items: center;
  width: 18px;
  height: 18px;
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
}

.chip-remove:hover {
  background: #d6e6ff;
}

.chips-adder {
  display: grid;
  grid-template-columns: minmax(180px, 1fr) minmax(200px, 1fr);
  gap: 8px;
}

.custom-chip-input {
  display: flex;
  gap: 6px;
}

/* Empty State */
.empty-box {
  padding: 32px 18px;
  text-align: center;
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius-md);
  background: var(--surface-soft);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.empty-title {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--ink);
}

/* Native Dialogs */
.ch-dialog {
  width: min(500px, calc(100vw - 28px));
  max-height: min(88dvh, 780px);
  padding: 0;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--surface);
  color: var(--ink);
  box-shadow: 0 20px 64px rgba(21, 43, 83, 0.24);
  overflow: hidden;
}

.ch-dialog.wide {
  width: min(780px, calc(100vw - 28px));
}

.ch-dialog[open] {
  display: flex;
  flex-direction: column;
}

.ch-dialog::backdrop {
  background: rgba(23, 32, 51, 0.42);
  backdrop-filter: blur(2px);
}

.ch-dialog-header {
  flex: none;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--line);
}

.ch-dialog-header h3 {
  margin: 0 0 3px;
  font-size: 17px;
  color: var(--ink);
}

.ch-dialog-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ch-dialog-footer {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 20px;
  border-top: 1px solid var(--line);
  background: var(--surface-soft);
}

/* Import Preview Table */
.import-options {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.import-channel-block h4 {
  margin: 4px 0 8px;
  font-size: 14px;
  color: var(--ink);
}

.mini-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.mini-table th,
.mini-table td {
  border-bottom: 1px solid var(--line);
  padding: 8px;
  text-align: left;
  vertical-align: middle;
}

.mini-table th {
  color: var(--ink-soft);
  font-weight: 650;
  background: var(--surface-soft);
}

.import-prompt-title {
  font-weight: 500;
  max-width: 220px;
  overflow-wrap: anywhere;
}

.asset-preview-pre {
  background: var(--surface-soft);
  border: 1px solid var(--line);
  padding: 14px;
  border-radius: var(--radius-sm);
  margin: 0;
  max-height: 55dvh;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12.5px;
  line-height: 1.6;
}

.spin {
  animation: spin 0.9s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 960px) {
  .channels-workspace {
    grid-template-columns: minmax(210px, 240px) minmax(0, 1fr);
    gap: 12px;
  }
  .form-grid,
  .chips-adder {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 720px) {
  .channels-workspace {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: 220px minmax(480px, 1fr);
    overflow-y: auto;
  }
  .detail-topbar,
  .detail-scroll-body {
    padding-inline: 14px;
  }
  .detail-tabs {
    padding-inline: 14px;
  }
}
</style>
