<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { AlertTriangle, AudioLines, CheckCircle2, ChevronDown, ChevronRight, Copy, Download, FolderOpen, LockKeyhole, RefreshCw, Save, Terminal } from 'lucide-vue-next'

import { usePolling } from '../../composables/usePolling'
import { rememberApiAddress } from '../../api/client'
import { getLocalCliStatus, type LocalCliStatus } from '../../api/storyboardTasks'
import {
  clearSecretSetting,
  getCleanupStatus,
  type CleanupStatus,
  getFfmpegStatus,
  getHardwareStatus,
  getSystemSettings,
  installFfmpeg,
  saveSystemSettings,
  type FfmpegStatus,
  type HardwareStatus,
  type SystemSettings,
  selectDirectory,
} from '../../api/settings'
import { confirmAction, showToast, usePageFeedback } from '../../services/feedback'

const voiceEngines = [
  { name: 'IndexTTS', language: '中文', root: 'index_tts_root', python: 'index_tts_python', model: 'index_tts_model_dir', device: 'index_tts_device' },
  { name: 'MOSS-TTS', language: '英文', root: 'moss_tts_root', python: 'moss_tts_python', model: 'moss_tts_model_dir', tokenizer: 'moss_tts_codec_dir', device: 'moss_tts_device' },
  { name: 'CosyVoice', language: '粤语', root: 'cosyvoice_root', python: 'cosyvoice_python', model: 'cosyvoice_model_dir' },
  { name: 'Qwen3-TTS', language: '兼容引擎', root: 'qwen_tts_root', python: 'qwen_tts_python', model: 'qwen_tts_model_dir', device: 'qwen_tts_device' },
] as const
type VoiceEngine = typeof voiceEngines[number]
const selectedEngine = ref<VoiceEngine>(voiceEngines[0])

const route = useRoute()
const section = computed(() => String(route.params.section || 'general'))
const settings = ref<SystemSettings | null>(null)
const ffmpegStatus = ref<FfmpegStatus | null>(null)
const hardwareStatus = ref<HardwareStatus | null>(null)
const loading = ref(true)
const saving = ref(false)
const error = ref('')
const message = ref('')
const savedSnapshot = ref('')
const lastSavedAt = ref<Date | null>(null)
const cleanupStatus = ref<CleanupStatus | null>(null)
const cleanupStatusError = ref('')
const cliStatus = ref<LocalCliStatus | null>(null)
const checkingCli = ref(false)

async function refreshCliStatus() {
  checkingCli.value = true
  try {
    cliStatus.value = await getLocalCliStatus()
  } catch (err) {
    cliStatus.value = null
    showToast({
      title: '本地 CLI 状态检测失败',
      description: err instanceof Error ? err.message : '请确认后端服务正常运行。',
      tone: 'warning',
    })
  } finally {
    checkingCli.value = false
  }
}
async function refreshCleanupStatus() {
  try {
    cleanupStatus.value = await getCleanupStatus()
    cleanupStatusError.value = ''
  } catch {
    cleanupStatus.value = null
    cleanupStatusError.value = '无法读取清理状态。若刚更新应用，请先重启 TubeAiFolw；当前不能确认清理功能已生效。'
  }
}
usePageFeedback(error, message, { errorTitle: '系统设置操作失败', messageTitle: '系统设置' })

const currentSnapshot = computed(() => settings.value ? JSON.stringify(settings.value) : '')
const dirty = computed(() => Boolean(settings.value && savedSnapshot.value && currentSnapshot.value !== savedSnapshot.value))
const savedSettings = computed(() => savedSnapshot.value ? JSON.parse(savedSnapshot.value) as SystemSettings : null)
const modifiedEngines = computed(() => {
  const current = settings.value
  const saved = savedSettings.value
  if (!current || !saved) return []
  return voiceEngines.filter(engine => {
    const keys = [engine.root, engine.python, ...('device' in engine ? [engine.device] : [])]
    return keys.some(key => current[key] !== saved[key])
  }).map(engine => engine.name)
})

async function copyEnginePath(path: string) {
  try {
    await navigator.clipboard.writeText(path)
    showToast({ title: '路径已复制', tone: 'success' })
  } catch {
    showToast({ title: '无法复制路径', description: '请选中路径后手动复制。', tone: 'warning' })
  }
}
const validationErrors = computed(() => {
  const value = settings.value
  if (!value) return []
  const issues: string[] = []
  if (!Number.isInteger(value.cleanup_retention_days) || value.cleanup_retention_days < 1 || value.cleanup_retention_days > 3650) issues.push('清理保留天数必须为 1–3650 的整数')
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value.cleanup_daily_time)) issues.push('请选择有效的每日清理时间')
  if (!value.app_host.trim()) issues.push('监听地址不能为空')
  if (!Number.isInteger(value.app_port) || value.app_port < 1 || value.app_port > 65535) issues.push('端口必须为 1–65535 的整数')
  if (value.deepseek_base_url.trim() && !/^https?:\/\//i.test(value.deepseek_base_url.trim())) issues.push('DeepSeek API 地址必须以 http:// 或 https:// 开头')
  if (!value.deepseek_pro_model.trim()) issues.push('DeepSeek Pro 模型名不能为空')
  if (!value.deepseek_flash_model.trim()) issues.push('DeepSeek Flash 模型名不能为空')
  if (!Number.isFinite(value.deepseek_timeout_seconds) || value.deepseek_timeout_seconds <= 0 || value.deepseek_timeout_seconds > 600) issues.push('DeepSeek 请求超时必须在 1–600 秒之间')
  if (!Number.isInteger(value.deepseek_max_tokens) || value.deepseek_max_tokens < 1 || value.deepseek_max_tokens > 65536) issues.push('DeepSeek 最大输出 Token 必须为 1–65536 的整数')
  if (!Number.isInteger(value.deepseek_retry_count) || value.deepseek_retry_count < 0 || value.deepseek_retry_count > 10) issues.push('DeepSeek 失败重试次数必须为 0–10 的整数')
  if (!Number.isInteger(value.codex_cli_timeout_seconds) || value.codex_cli_timeout_seconds < 60 || value.codex_cli_timeout_seconds > 3600) issues.push('本地 CLI 超时时间必须为 60–3600 秒的整数')
  return issues
})

async function load() {
  loading.value = true
  error.value = ''
  try {
    settings.value = await getSystemSettings()
    savedSnapshot.value = JSON.stringify(settings.value)
    if (section.value === 'diagnostics') void refreshEnvironment()
    void refreshCleanupStatus()
  } catch (err) { error.value = err instanceof Error ? err.message : '系统设置加载失败' }
  finally { loading.value = false }
}

const detecting = ref(false)
const detectionError = ref('')
async function refreshEnvironment() {
  if (detecting.value) return
  detecting.value = true
  detectionError.value = ''
  const results = await Promise.allSettled([getFfmpegStatus(), getHardwareStatus()])
  if (results[0].status === 'fulfilled') ffmpegStatus.value = results[0].value
  if (results[1].status === 'fulfilled') hardwareStatus.value = results[1].value
  if (results.some(result => result.status === 'rejected')) detectionError.value = '部分环境检测失败，可重试；配置仍可编辑。'
  detecting.value = false
}


async function save() {
  if (!settings.value || saving.value) return
  if (typeof settings.value.cleanup_enabled !== 'boolean') {
    error.value = '当前后端尚未加载自动清理功能，请重启 TubeAiFolw 后重新设置。'
    return
  }
  if (validationErrors.value.length) { error.value = validationErrors.value[0]; return }
  saving.value = true
  try {
    const submitted = { ...settings.value }
    const saved = await saveSystemSettings(submitted)
    const current = settings.value
    const pendingChanges = Object.fromEntries(
      Object.entries(current).filter(([key, value]) => value !== submitted[key as keyof SystemSettings]),
    )
    settings.value = { ...saved, ...pendingChanges }
    savedSnapshot.value = JSON.stringify(saved)
    lastSavedAt.value = new Date()
    rememberApiAddress(saved.app_host, saved.app_port)
    message.value = '设置已保存'
    await refreshCleanupStatus()
  } catch (err) { error.value = err instanceof Error ? err.message : '保存失败' }
  finally { saving.value = false }
}

async function chooseWorkspace() {
  if (!settings.value) return
  const selected = await selectDirectory(settings.value.workspace_dir, '选择工作目录')
  if (selected) settings.value.workspace_dir = selected
}

async function clearDeepSeekApiKey() {
  if (!settings.value || saving.value) return
  const confirmed = await confirmAction({
    title: '清除 DeepSeek API Key？',
    description: '清除后需要重新填写 API Key 才能调用 DeepSeek 接口生成分镜提示词。',
    confirmText: '确认清除',
    tone: 'warning',
  })
  if (!confirmed) return
  saving.value = true
  try {
    const saved = await clearSecretSetting('deepseek_api_key')
    settings.value = { ...settings.value, deepseek_api_key: '', deepseek_api_key_configured: saved.deepseek_api_key_configured }
    if (savedSnapshot.value) {
      const parsed = JSON.parse(savedSnapshot.value) as SystemSettings
      parsed.deepseek_api_key = ''
      parsed.deepseek_api_key_configured = saved.deepseek_api_key_configured
      savedSnapshot.value = JSON.stringify(parsed)
    }
    message.value = 'DeepSeek API Key 已清除'
  } catch (err) { error.value = err instanceof Error ? err.message : '清除失败' }
  finally { saving.value = false }
}

async function reloadSettings() {
  if (dirty.value) {
    const confirmed = await confirmAction({
      title: '放弃未保存的修改？',
      description: '重新加载会读取已保存的本地配置。',
      confirmText: '放弃并重新加载',
      tone: 'warning',
    })
    if (!confirmed) return
  }
  await load()
}

async function downloadFfmpeg() {
  saving.value = true
  try {
    const result = await installFfmpeg()
    settings.value = result.settings
    savedSnapshot.value = JSON.stringify(settings.value)
    ffmpegStatus.value = result.status
    message.value = 'FFmpeg 已安装并完成检测'
  } catch (err) { error.value = err instanceof Error ? err.message : 'FFmpeg 安装失败' }
  finally { saving.value = false }
}

function exportDiagnostics() {
  const safeSettings = settings.value
    ? { ...settings.value, deepseek_api_key: '', seedream_api_key: '' }
    : null
  const report = JSON.stringify({
    generated_at: new Date().toISOString(),
    settings: safeSettings,
    ffmpeg: ffmpegStatus.value,
    hardware: hardwareStatus.value,
  }, null, 2)
  const url = URL.createObjectURL(new Blob([report], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = 'TubeAiFolw-diagnostics.json'; link.click(); URL.revokeObjectURL(url)
}

function handleBeforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

async function canLeaveSettings() {
  if (saving.value) return false
  if (!dirty.value) return true
  const confirmed = await confirmAction({
    title: '有未保存的设置',
    description: '离开此页面会丢失当前修改。',
    confirmText: '放弃修改并离开',
    tone: 'warning',
  })
  if (confirmed && settings.value && savedSnapshot.value) settings.value = JSON.parse(savedSnapshot.value) as SystemSettings
  return confirmed
}

onBeforeRouteLeave(canLeaveSettings)
onBeforeRouteUpdate(canLeaveSettings)
watch(section, (value) => { if (value === 'diagnostics' && settings.value) void refreshEnvironment() })
onMounted(() => { window.addEventListener('beforeunload', handleBeforeUnload); void load() })
onBeforeUnmount(() => window.removeEventListener('beforeunload', handleBeforeUnload))
usePolling(refreshCleanupStatus, 15000, { immediate: false })
</script>

<template>
  <section class="settings-page settings-design-page">
    <div v-if="loading" class="taf-state" role="status"><RefreshCw class="spin" :size="18" aria-hidden="true" />正在加载系统设置…</div>
    <template v-else-if="settings">
      <div v-if="detecting" class="taf-state" role="status">
        <RefreshCw class="spin" :size="18" aria-hidden="true" />正在检测本地环境…
      </div>
      <div v-if="detectionError" class="taf-state">
        <p role="alert">{{ detectionError }}</p>
        <button type="button" @click="refreshEnvironment">重试检测</button>
      </div>
      <Teleport to="#settings-header-actions">
        <template v-if="section === 'diagnostics'">
          <button class="secondary-button" type="button" :disabled="saving || detecting" @click="refreshEnvironment"><RefreshCw />重新检测</button>
          <button class="secondary-button" type="button" @click="exportDiagnostics"><Download />导出报告</button>
        </template>
        <template v-else>
          <div class="settings-save-state" :class="{ dirty }" role="status">
            <AlertTriangle v-if="dirty" :size="16" /><CheckCircle2 v-else :size="16" />
            <span>{{ dirty ? '修改尚未保存' : lastSavedAt ? `${lastSavedAt.toLocaleTimeString()} 已保存` : '当前设置已同步' }}</span>
          </div>
          <button class="secondary-button" type="button" :disabled="saving" @click="reloadSettings"><RefreshCw />重新加载</button>
          <button class="primary-button" type="button" :disabled="saving || !dirty || validationErrors.length > 0" @click="save"><Save />{{ saving ? '保存中...' : '保存设置' }}</button>
        </template>
      </Teleport>
      <div v-if="validationErrors.length" class="settings-validation" role="alert"><AlertTriangle :size="17" /><div><strong>请先修正以下配置</strong><span v-for="item in validationErrors" :key="item">{{ item }}</span></div></div>

      <div v-if="section === 'general'" class="setting-grid two general-settings">
        <article class="setting-card"><h3>路径</h3><div class="form-list"><label><span>工作目录</span><div class="input-action"><input v-model="settings.workspace_dir" /><button @click="chooseWorkspace">浏览</button></div></label><label><span>FFmpeg</span><input v-model="settings.ffmpeg_path" /></label><label><span>ffprobe</span><input v-model="settings.ffprobe_path" /></label></div></article>
        <article class="setting-card"><h3>自动清理</h3><div class="form-list">
          <label><span>启用每日自动清理</span><input v-model="settings.cleanup_enabled" type="checkbox" /></label>
          <details class="setting-help"><summary>清理运行状态 <ChevronDown /></summary><div aria-live="polite">
            <p v-if="cleanupStatusError" role="alert">{{ cleanupStatusError }}</p>
            <template v-if="cleanupStatus">
              <p><strong>已保存配置：{{ cleanupStatus.enabled ? '已启用' : '已关闭' }}</strong> · 保留 {{ cleanupStatus.retention_days }} 天 · 每天 {{ cleanupStatus.daily_time }} · {{ cleanupStatus.completed_voice_tasks ? '包含已完成配音音频' : '仅历史日志' }}</p>
              <p>调度器：{{ cleanupStatus.worker_alive ? '运行中' : '未运行，请重启应用' }}</p>
              <p>下次执行：{{ !cleanupStatus.enabled ? '未启用' : cleanupStatus.catchup_pending ? '等待补执行（通常一分钟内）' : cleanupStatus.next_run_at ? new Date(cleanupStatus.next_run_at).toLocaleString() : '未知' }}</p>
              <p v-if="cleanupStatus.last_run">最近执行：{{ new Date(cleanupStatus.last_run.finished_at).toLocaleString() }}；删除 {{ cleanupStatus.last_run.deleted_tasks }} 个任务、{{ cleanupStatus.last_run.deleted_logs }} 个日志；失败 {{ cleanupStatus.last_run.errors }} 项。</p>
              <p v-else>最近执行：尚无执行记录。保存设置不会立即同步执行清理。</p>
              <p v-if="cleanupStatus.error" role="alert">{{ cleanupStatus.error }}</p>
            </template>
            <button type="button" class="ghost-button" style="margin-top: 8px" @click="refreshCleanupStatus">刷新清理状态</button>
          </div>
          </details>
          <label><span>保留天数</span><input v-model.number="settings.cleanup_retention_days" type="number" min="1" max="3650" /></label>
          <label><span>每天执行时间（本机时间）</span><input v-model="settings.cleanup_daily_time" type="time" /></label>
          <label><span>同时删除过期的已完成配音任务和音频</span><input v-model="settings.cleanup_completed_voice_tasks" type="checkbox" /></label>
        </div><details class="setting-help"><summary>查看清理范围与保留规则 <ChevronDown /></summary><div><p>永久删除超过保留天数的引擎轮转日志、已完成配音任务的日志；勾选音频清理后，也会删除对应任务记录与生成文件，不进入回收站。任务按完成时间、日志按最后修改时间计算。</p><p>保留运行中、排队、暂停、失败任务，以及视频项目、音色、模型和当前运行日志。应用运行时每天执行，错过时间会在下次启动后补执行。</p></div></details></article>
        <article class="setting-card"><h3>本地服务</h3><div class="form-list"><label><span>监听地址</span><select v-model="settings.app_host"><option value="127.0.0.1">127.0.0.1（仅本机）</option><option value="localhost">localhost（仅本机）</option></select></label><label><span>端口</span><input v-model.number="settings.app_port" type="number" /></label></div><small>Engine 固定为仅本机访问，避免项目文件和 BYOK 操作暴露到局域网。</small></article>
        <article class="setting-card"><h3>DeepSeek 分镜接口</h3><div class="form-list">
          <label><span>API Key</span><div class="input-action"><input v-model="settings.deepseek_api_key" type="password" autocomplete="off" spellcheck="false" :placeholder="settings.deepseek_api_key_configured ? '已安全保存（留空则保持不变）' : 'sk-...'" /><button v-if="settings.deepseek_api_key_configured" type="button" :disabled="saving" @click="clearDeepSeekApiKey">清除</button></div></label>
          <label><span>API 地址</span><input v-model="settings.deepseek_base_url" placeholder="https://api.deepseek.com" spellcheck="false" /></label>
          <label><span>Pro 模型（黄金前 3 分钟 / 质检修复）</span><input v-model="settings.deepseek_pro_model" placeholder="deepseek-v4-pro" spellcheck="false" /></label>
          <label><span>Flash 模型（常规分镜批次）</span><input v-model="settings.deepseek_flash_model" placeholder="deepseek-flash" spellcheck="false" /></label>
          <label><span>单次读取超时（秒）</span><input v-model.number="settings.deepseek_timeout_seconds" type="number" min="30" max="600" /></label>
          <label><span>基础最大输出 Token（Pro 最低 32768）</span><input v-model.number="settings.deepseek_max_tokens" type="number" min="1024" max="65536" step="1024" /></label>
          <label><span>失败重试次数</span><input v-model.number="settings.deepseek_retry_count" type="number" min="0" max="10" /></label>
        </div><small>使用 DeepSeek 官方 OpenAI 兼容接口（流式接收）。密钥加密保存于本机凭据库，不会写入日志或导出文件。</small></article>
        <article class="setting-card"><h3>本地 AI CLI（Stage 1 策划）</h3><div class="form-list">
          <label><span>默认本地 CLI</span><select v-model="settings.local_ai_cli_provider"><option value="codex">Codex CLI（推荐）</option><option value="antigravity">Antigravity CLI（预留）</option></select></label>
          <label><span>Codex CLI 路径</span><input v-model="settings.codex_cli_path" placeholder="codex" spellcheck="false" /></label>
          <label><span>Codex 模型（留空用本机默认）</span><input v-model="settings.codex_cli_model" placeholder="留空使用默认模型" spellcheck="false" /></label>
          <label><span>单轮执行超时（秒）</span><input v-model.number="settings.codex_cli_timeout_seconds" type="number" min="60" max="3600" /></label>
          <label><span>Antigravity CLI 路径（预留）</span><input v-model="settings.antigravity_cli_path" placeholder="agy" spellcheck="false" /></label>
          <label><span>Antigravity 参数模板（预留）</span><input v-model="settings.antigravity_cli_args_template" placeholder="留空暂不启用" spellcheck="false" /></label>
          <div class="cli-check-row">
            <button type="button" class="secondary-button" :disabled="checkingCli" @click="refreshCliStatus">{{ checkingCli ? '检测中...' : '检测 CLI 状态' }}</button>
            <small v-if="cliStatus?.providers?.codex" :class="cliStatus.providers.codex.available ? 'ok' : 'warn'">Codex：{{ cliStatus.providers.codex.available ? `已就绪 (${cliStatus.providers.codex.version})` : cliStatus.providers.codex.message }}</small>
          </div>
        </div><small>复用本机已登录的 Codex CLI 非交互式执行 Stage 1 分镜策划，运行在独立沙箱目录内。</small></article>

      </div>

      <div v-else-if="section === 'tts'" class="engine-settings-panel">
        <div class="engine-settings-grid">
          <div class="setting-card engine-settings-list" role="group" aria-label="选择配音引擎">
            <button
              v-for="engine in voiceEngines"
              :key="engine.name"
              type="button"
              :aria-pressed="selectedEngine.name === engine.name"
              aria-controls="engine-settings-detail"
              @click="selectedEngine = engine"
            >
              <span class="engine-settings-icon"><AudioLines :size="20" aria-hidden="true" /></span>
              <span class="engine-settings-title">
                <strong>{{ engine.name }}</strong>
                <span class="engine-settings-meta">
                  <small>{{ engine.language }}</small>
                  <small v-if="modifiedEngines.includes(engine.name)" class="engine-settings-dirty">未保存</small>
                </span>
              </span>
              <ChevronRight class="engine-settings-chevron" :size="16" aria-hidden="true" />
            </button>
          </div>
          <article id="engine-settings-detail" class="setting-card engine-settings-detail" aria-labelledby="engine-settings-title">
            <header class="engine-settings-header">
              <span class="engine-settings-icon"><AudioLines :size="22" aria-hidden="true" /></span>
              <div>
                <h3 id="engine-settings-title">{{ selectedEngine.name }}</h3>
                <p>{{ selectedEngine.language }}</p>
              </div>
            </header>
            <section :key="selectedEngine.name" class="engine-settings-section" aria-labelledby="engine-runtime-title">
              <h4 id="engine-runtime-title"><Terminal :size="16" aria-hidden="true" />运行环境</h4>
              <div class="engine-settings-fields">
                <label>
                  <span>引擎根目录</span>
                  <input v-model="settings[selectedEngine.root]" :title="settings[selectedEngine.root] ?? undefined" spellcheck="false" />
                </label>
                <label>
                  <span>Python 可执行文件</span>
                  <input v-model="settings[selectedEngine.python]" :title="settings[selectedEngine.python] ?? undefined" spellcheck="false" />
                </label>
                <label v-if="'device' in selectedEngine">
                  <span>运行设备</span>
                  <input class="engine-settings-device" v-model="settings[selectedEngine.device]" placeholder="如 cpu 或 cuda:0" spellcheck="false" />
                </label>
              </div>
            </section>
            <section class="engine-settings-section" aria-labelledby="engine-models-title">
              <h4 id="engine-models-title"><FolderOpen :size="16" aria-hidden="true" />模型文件</h4>
              <p class="engine-settings-note"><LockKeyhole :size="13" aria-hidden="true" />路径由 TubeAiFolw 管理，只读</p>
              <div class="engine-settings-fields">
                <div
                  v-for="field in [
                    { key: selectedEngine.model, label: '模型目录' },
                    ...('tokenizer' in selectedEngine ? [{ key: selectedEngine.tokenizer, label: '音频 Tokenizer' }] : []),
                  ]"
                  :key="field.key"
                  class="engine-settings-fields-item"
                >
                  <label :for="field.key">{{ field.label }}</label>
                  <div class="engine-settings-path">
                    <input :id="field.key" :value="settings[field.key]" :title="settings[field.key] ?? undefined" readonly />
                    <button
                      type="button"
                      class="ghost-button"
                      :aria-label="`复制${field.label}路径`"
                      :disabled="!settings[field.key]"
                      @click="copyEnginePath(settings[field.key] ?? '')"
                    ><Copy :size="15" aria-hidden="true" />复制</button>
                  </div>
                </div>
              </div>
            </section>
          </article>
        </div>
      </div>

      <div v-else class="setting-stack diagnostics-stack">
        <article class="setting-card diag-tools-card">
          <h3>音视频工具</h3>
          <p class="diag-version" :class="ffmpegStatus?.installed ? 'ok' : 'warn'">{{ detecting ? '正在检测…' : ffmpegStatus?.installed ? ffmpegStatus.version : 'FFmpeg 或 ffprobe 未就绪' }}</p>
          <p class="diag-path">FFmpeg · <code>{{ ffmpegStatus?.ffmpeg_path || settings.ffmpeg_path }}</code></p>
          <p class="diag-path">ffprobe · <code>{{ ffmpegStatus?.ffprobe_path || settings.ffprobe_path }}</code></p>
          <p v-if="ffmpegStatus?.movie_timescale_supported === false" class="warn">
            当前 FFmpeg 不支持 movie_timescale。视频合并将仅设置视频轨道时间基，并校验成片帧数和时长。
          </p>
          <button v-if="ffmpegStatus?.platform_supported && !ffmpegStatus.installed" type="button" class="primary-button" :disabled="saving || detecting" @click="downloadFfmpeg">自动安装 FFmpeg</button>
          <p v-if="hardwareStatus?.os.name === 'Darwin' && !ffmpegStatus?.installed">在终端执行 <code>brew install ffmpeg</code> 后重新检测，或在路径设置中分别指定两个工具。</p>
          <p v-if="hardwareStatus?.hardware_encoders.length" class="diag-encoders">可用硬件编码器 · {{ hardwareStatus.hardware_encoders.join('、') }}</p>
        </article>
        <div v-if="hardwareStatus" class="setting-metrics three">
          <article><div><small>本地配音环境</small><strong :class="`rating-${hardwareStatus.rating}`">{{ hardwareStatus.rating === 'recommended' ? '推荐配置' : hardwareStatus.rating === 'compatible' ? '兼容配置' : '受限配置' }}</strong><em>{{ hardwareStatus.ffmpeg_available ? 'FFmpeg 可用' : '需要安装 FFmpeg' }}</em></div></article>
          <article><div><small>{{ hardwareStatus.os.name === 'Darwin' && hardwareStatus.os.version === 'arm64' ? '统一内存' : '内存' }}</small><strong>{{ hardwareStatus.memory.total_gb ?? '未知' }} GB</strong><em v-if="hardwareStatus.memory.load_percent !== undefined">当前负载 {{ hardwareStatus.memory.load_percent }}%</em></div></article>
          <article><div><small>工作盘可用空间</small><strong>{{ hardwareStatus.disk.free_gb }} GB</strong><em>{{ hardwareStatus.disk.path }}</em></div></article>
        </div>
        <article v-if="hardwareStatus" class="setting-card diagnostic-table">
          <h3>本地运行环境</h3>
          <div class="table-head"><span>组件</span><span>状态</span><span>详情</span></div>
          <p><strong>操作系统</strong><b class="ok">可用</b><em>{{ hardwareStatus.os.name === 'Darwin' ? 'macOS' : hardwareStatus.os.name }} {{ hardwareStatus.os.release }} · {{ hardwareStatus.os.version }}</em></p>
          <p><strong>CPU</strong><b class="ok">{{ hardwareStatus.cpu.logical_cores ?? '—' }} 线程</b><em>{{ hardwareStatus.cpu.name }}</em></p>
          <p v-if="hardwareStatus.os.name === 'Darwin'"><strong>图形设备</strong><b>{{ hardwareStatus.os.version }}</b><em>{{ hardwareStatus.gpus.map(gpu => gpu.name).join('、') || '未检测到设备信息' }} · 云端计算不依赖本机 CUDA</em></p>
          <p v-else><strong>GPU / CUDA</strong><b :class="hardwareStatus.gpus.length ? 'ok' : 'warn'">{{ hardwareStatus.gpus.length ? `${hardwareStatus.gpus.length} 张` : '未检测' }}</b><em>{{ hardwareStatus.gpus.length ? hardwareStatus.gpus.map(gpu => `${gpu.name} · ${gpu.vram_total_mb ?? '未知'} MB`).join('；') : '本地配音能力取决于所选引擎' }}{{ hardwareStatus.cuda_version ? ` · CUDA ${hardwareStatus.cuda_version}` : '' }}</em></p>
          <p><strong>FFmpeg</strong><b :class="hardwareStatus.ffmpeg_available ? 'ok' : 'bad'">{{ hardwareStatus.ffmpeg_available ? '可用' : '缺失' }}</b><em>{{ ffmpegStatus?.ffmpeg_path || settings.ffmpeg_path }}</em></p>
        </article>
      </div>

    </template>
    <div v-else class="taf-state"><p role="alert">{{ error || "设置加载失败" }}</p><button type="button" @click="load">重新加载</button></div>
  </section>
</template>

<style scoped>
.cli-check-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 2px;
}
.cli-check-row small {
  font-size: 12.5px;
  font-weight: 500;
}
.diag-tools-card p {
  margin: 0 0 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink-soft);
}
.diag-tools-card p:last-child {
  margin-bottom: 0;
}
.diag-tools-card .diag-version {
  font-weight: 600;
}
.diag-tools-card code {
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 5px;
  color: var(--ink);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  padding: 1px 6px;
}
.diag-tools-card .primary-button {
  margin: 4px 0 8px;
}
</style>
