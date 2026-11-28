<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { AlertTriangle, CheckCircle2, ChevronDown, Download, RefreshCw, Save } from 'lucide-vue-next'

import { rememberApiAddress } from '../../api/client'
import {
  clearSystemSecret,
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
import { confirmAction, usePageFeedback } from '../../services/feedback'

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
let cleanupTimer: ReturnType<typeof setInterval> | undefined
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

const copy: Record<string, [string, string]> = {
  general: ['基础与存储', '配置本地服务、工作目录和工具路径'],
  'ai-services': ['AI 服务', '配置文本模型连接参数'],
  tts: ['配音引擎', '中文 IndexTTS、英文 MOSS-TTS、粤语 CosyVoice，保留 Qwen3-TTS'],
  'image-generation': ['图片生成', '配置 Doubao Seedream 5.0 Flash 云端 API'],
  diagnostics: ['系统诊断', '检查本地运行环境'],
}
const title = computed(() => copy[section.value]?.[0] || '系统设置')
const subtitle = computed(() => copy[section.value]?.[1] || '')
const currentSnapshot = computed(() => settings.value ? JSON.stringify(settings.value) : '')
const dirty = computed(() => Boolean(settings.value && savedSnapshot.value && currentSnapshot.value !== savedSnapshot.value))
const validationErrors = computed(() => {
  const value = settings.value
  if (!value) return []
  const issues: string[] = []
  if (!Number.isInteger(value.cleanup_retention_days) || value.cleanup_retention_days < 1 || value.cleanup_retention_days > 3650) issues.push('清理保留天数必须为 1–3650 的整数')
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value.cleanup_daily_time)) issues.push('请选择有效的每日清理时间')
  if (!value.app_host.trim()) issues.push('监听地址不能为空')
  if (!Number.isInteger(value.app_port) || value.app_port < 1 || value.app_port > 65535) issues.push('端口必须为 1–65535 的整数')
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

async function clearKey(provider: 'deepseek' | 'seedream') {
  if (!settings.value || saving.value) return
  const isDeepseek = provider === 'deepseek'
  const label = isDeepseek ? 'DeepSeek' : 'Seedream'
  const confirmed = await confirmAction({
    title: `清除 ${label} API Key？`,
    description: isDeepseek
      ? '风格优化将暂停，直到重新配置密钥。'
      : 'Seedream 图片生成将暂停，直到重新配置密钥。',
    confirmText: '清除密钥',
    tone: 'danger',
  })
  if (!confirmed || !settings.value || saving.value) return
  const key = `${provider}_api_key` as const
  const configured = `${provider}_api_key_configured` as const
  const draftKey = settings.value[key]
  saving.value = true
  error.value = ''
  try {
    const updated = await clearSystemSecret(key)
    const saved = JSON.parse(savedSnapshot.value) as SystemSettings
    saved[key] = updated[key]
    saved[configured] = updated[configured]
    savedSnapshot.value = JSON.stringify(saved)
    settings.value[configured] = updated[configured]
    if (settings.value[key] === draftKey) settings.value[key] = updated[key]
    message.value = `${label} 密钥已清除`
  } catch (err) {
    error.value = err instanceof Error ? err.message : '清除密钥失败'
  } finally {
    saving.value = false
  }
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
  const report = JSON.stringify({
    generated_at: new Date().toISOString(),
    settings: settings.value,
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
onMounted(() => { cleanupTimer = setInterval(() => { void refreshCleanupStatus() }, 15000) })
onBeforeUnmount(() => { if (cleanupTimer) clearInterval(cleanupTimer) })
</script>

<template>
  <section class="settings-page settings-design-page">
    <div v-if="loading" class="settings-loading"><RefreshCw class="spin" :size="22" /> 正在加载系统设置...</div>
    <template v-else-if="settings">
      <p v-if="detecting" role="status">正在检测本地环境，配置可继续编辑…</p>
      <p v-if="detectionError" role="alert">{{ detectionError }} <button @click="refreshEnvironment">重试检测</button></p>
      <div class="settings-page-head"><div><h2>{{ title }}</h2><p>{{ subtitle }}</p></div><span v-if="dirty" class="settings-dirty-badge">有未保存修改</span></div>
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
            <button type="button" @click="refreshCleanupStatus">刷新清理状态</button>
          </div>
          </details>
          <label><span>保留天数</span><input v-model.number="settings.cleanup_retention_days" type="number" min="1" max="3650" /></label>
          <label><span>每天执行时间（本机时间）</span><input v-model="settings.cleanup_daily_time" type="time" /></label>
          <label><span>同时删除过期的已完成配音任务和音频</span><input v-model="settings.cleanup_completed_voice_tasks" type="checkbox" /></label>
        </div><details class="setting-help"><summary>查看清理范围与保留规则 <ChevronDown /></summary><div><p>永久删除超过保留天数的引擎轮转日志、已完成配音任务的日志；勾选音频清理后，也会删除对应任务记录与生成文件，不进入回收站。任务按完成时间、日志按最后修改时间计算。</p><p>保留运行中、排队、暂停、失败任务，以及视频项目、音色、模型和当前运行日志。应用运行时每天执行，错过时间会在下次启动后补执行。</p></div></details></article>
        <article class="setting-card"><h3>本地服务</h3><div class="form-list"><label><span>监听地址</span><select v-model="settings.app_host"><option value="127.0.0.1">127.0.0.1（仅本机）</option><option value="localhost">localhost（仅本机）</option></select></label><label><span>端口</span><input v-model.number="settings.app_port" type="number" /></label></div><small>Engine 固定为仅本机访问，避免项目文件和 BYOK 操作暴露到局域网。</small></article>

      </div>

      <div v-else-if="section === 'ai-services'" class="ai-settings-accordion">
        <article class="setting-card"><h3>DeepSeek 云端文本模型</h3><p>风格中心使用此服务生成风格优化建议。</p><div class="form-list">
              <label><span>基础 URL</span><input v-model="settings.deepseek_base_url" /></label>
              <label><span>模型</span><select v-model="settings.deepseek_model"><option>deepseek-v4-flash</option><option>deepseek-v4-pro</option></select></label>
              <label><span>API Key</span><input v-model="settings.deepseek_api_key" type="password" :placeholder="settings.deepseek_api_key_configured ? '已安全保存；输入新密钥可替换' : '输入 DeepSeek API Key'" /></label>
              <label><span>超时（秒）</span><input v-model.number="settings.deepseek_timeout_seconds" type="number" /></label>
            </div>
            <div v-if="settings.deepseek_api_key_configured" class="ai-danger-row"><span>密钥由系统安全存储，不会写入项目文件。</span><button type="button" :disabled="saving" @click="clearKey('deepseek')">清除密钥</button></div>
        </article>
      </div>

      <div v-else-if="section === 'tts'" class="setting-grid two">
        <details class="setting-card engine-settings" open><summary>中文 <small>IndexTTS</small></summary><div class="form-list"><label><span>根目录</span><input v-model="settings.index_tts_root" /></label><label><span>Python</span><input v-model="settings.index_tts_python" /></label><label><span>模型目录</span><input v-model="settings.index_tts_model_dir" /></label><label><span>设备</span><input v-model="settings.index_tts_device" /></label></div></details>
        <details class="setting-card engine-settings"><summary>English <small>MOSS-TTS</small></summary><div class="form-list"><label><span>根目录</span><input v-model="settings.moss_tts_root" /></label><label><span>Python</span><input v-model="settings.moss_tts_python" /></label><label><span>模型目录</span><input v-model="settings.moss_tts_model_dir" /></label><label><span>音频 Tokenizer</span><input v-model="settings.moss_tts_codec_dir" /></label><label><span>设备</span><input v-model="settings.moss_tts_device" /></label></div></details>
        <details class="setting-card engine-settings"><summary>粤语 <small>CosyVoice</small></summary><div class="form-list"><label><span>根目录</span><input v-model="settings.cosyvoice_root" /></label><label><span>Python</span><input v-model="settings.cosyvoice_python" /></label><label><span>模型目录</span><input v-model="settings.cosyvoice_model_dir" /></label></div></details>
        <details class="setting-card engine-settings"><summary>兼容引擎 <small>Qwen3-TTS</small></summary><div class="form-list"><label><span>根目录</span><input v-model="settings.qwen_tts_root" /></label><label><span>Python</span><input v-model="settings.qwen_tts_python" /></label><label><span>模型目录</span><input v-model="settings.qwen_tts_model_dir" /></label><label><span>设备</span><input v-model="settings.qwen_tts_device" /></label></div></details>
      </div>


      <div v-else-if="section === 'image-generation'" class="setting-stack">
        <article class="setting-card"><h3>Doubao Seedream 5.0 <small>火山方舟 · BYOK</small></h3><div class="form-grid compact-form"><label><span>图片模型</span><select v-model="settings.image_generation_provider_id"><option value="image.seedream_5_flash">Seedream 5.0 Flash</option></select></label><label class="wide"><span>API Key</span><input v-model="settings.seedream_api_key" type="password" :placeholder="settings.seedream_api_key_configured ? '已由 Windows DPAPI 安全保存；输入新密钥可替换' : '输入火山方舟 API Key'" /></label><label class="wide"><span>全局排除内容</span><textarea v-model="settings.image_generation_negative_prompt"></textarea></label></div><p>使用火山方舟 API Key。输出固定为 16:9、2848×1600、PNG、无明水印和 Base64 本地持久化；请求串行执行，仅对连接未建立或明确拒绝的限流请求重试，结果不确定时不自动重发。</p><p>TubeAiFolw 已禁用本地图片模型，图片只能通过用户配置的云端 API 生成。</p><div v-if="settings.seedream_api_key_configured" class="ai-danger-row"><span>密钥不会写入项目文件、任务快照或日志。</span><button type="button" :disabled="saving" @click="clearKey('seedream')">清除密钥</button></div></article>
      </div>

      <div v-else class="setting-stack diagnostics-stack">
        <article class="setting-card"><h3>音频工具</h3><p>{{ detecting ? '正在检测 FFmpeg…' : ffmpegStatus?.installed ? ffmpegStatus.version : '未检测到 FFmpeg' }}</p><p>{{ ffmpegStatus?.ffmpeg_path || settings.ffmpeg_path }}</p><button v-if="ffmpegStatus && !ffmpegStatus.installed" :disabled="saving || detecting" @click="downloadFfmpeg">自动安装 FFmpeg</button></article>
        <div v-if="hardwareStatus" class="setting-metrics three">
          <article><div><small>本地配音环境</small><strong :class="`rating-${hardwareStatus.rating}`">{{ hardwareStatus.rating === 'recommended' ? '推荐配置' : hardwareStatus.rating === 'compatible' ? '兼容配置' : '受限配置' }}</strong><em>{{ hardwareStatus.ffmpeg_available ? 'FFmpeg 可用' : '需要安装 FFmpeg' }}</em></div></article>
          <article><div><small>内存</small><strong>{{ hardwareStatus.memory.total_gb ?? '未知' }} GB</strong><em v-if="hardwareStatus.memory.load_percent !== undefined">当前负载 {{ hardwareStatus.memory.load_percent }}%</em></div></article>
          <article><div><small>工作盘可用空间</small><strong>{{ hardwareStatus.disk.free_gb }} GB</strong><em>{{ hardwareStatus.disk.path }}</em></div></article>
        </div>
        <article v-if="hardwareStatus" class="setting-card diagnostic-table">
          <h3>本地运行环境</h3>
          <div class="table-head"><span>组件</span><span>状态</span><span>详情</span></div>
          <p><strong>操作系统</strong><b class="ok">可用</b><em>{{ hardwareStatus.os.name }} {{ hardwareStatus.os.release }} · {{ hardwareStatus.os.version }}</em></p>
          <p><strong>CPU</strong><b class="ok">{{ hardwareStatus.cpu.logical_cores ?? '—' }} 线程</b><em>{{ hardwareStatus.cpu.name }}</em></p>
          <p><strong>GPU / CUDA</strong><b :class="hardwareStatus.gpus.length ? 'ok' : 'warn'">{{ hardwareStatus.gpus.length ? `${hardwareStatus.gpus.length} 张` : '未检测' }}</b><em>{{ hardwareStatus.gpus.length ? hardwareStatus.gpus.map(gpu => `${gpu.name} · ${gpu.vram_total_mb ?? '未知'} MB`).join('；') : '本地配音能力取决于所选引擎' }}{{ hardwareStatus.cuda_version ? ` · CUDA ${hardwareStatus.cuda_version}` : '' }}</em></p>
          <p><strong>FFmpeg</strong><b :class="hardwareStatus.ffmpeg_available ? 'ok' : 'bad'">{{ hardwareStatus.ffmpeg_available ? '可用' : '缺失' }}</b><em>{{ ffmpegStatus?.ffmpeg_path || settings.ffmpeg_path }}</em></p>
        </article>
      </div>

      <footer class="settings-actions" :class="{ 'diagnostic-actions': section === 'diagnostics' }">
        <div v-if="section !== 'diagnostics'" class="settings-save-state" :class="{ dirty }"><CheckCircle2 v-if="!dirty" :size="16" /><AlertTriangle v-else :size="16" /><span>{{ dirty ? '修改尚未保存' : lastSavedAt ? `${lastSavedAt.toLocaleTimeString()} 已保存` : '当前设置已同步' }}</span></div>
        <button class="secondary-button" type="button" :disabled="saving || (section === 'diagnostics' && detecting)" @click="section === 'diagnostics' ? refreshEnvironment() : reloadSettings()"><RefreshCw />{{ section === 'diagnostics' ? '重新检测' : '重新加载' }}</button>
        <button v-if="section === 'diagnostics'" class="secondary-button" type="button" @click="exportDiagnostics"><Download />导出报告</button>
        <button v-if="section !== 'diagnostics'" class="primary-button" type="button" :disabled="saving || !dirty || validationErrors.length > 0" @click="save"><Save />{{ saving ? '保存中...' : dirty ? '保存设置' : '已保存' }}</button>
      </footer>
    </template>
    <div v-else class="taf-state"><p role="alert">{{ error || "设置加载失败" }}</p><button type="button" @click="load">重新加载</button></div>
  </section>
</template>
