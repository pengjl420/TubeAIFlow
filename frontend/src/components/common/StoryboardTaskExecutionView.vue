<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import {
  AlertCircle,
  AlertTriangle,
  ArrowDown,
  ArrowDownToLine,
  Bot,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  FileCode2,
  Info,
  Layers,
  LoaderCircle,
  Terminal,
  Wrench,
} from 'lucide-vue-next'
import {
  storyboardTaskCliLogUrl,
  type StoryboardExecutionEvent,
  type StoryboardExecutionView,
  type StoryboardTask,
} from '../../api/storyboardTasks'
import { showToast } from '../../services/feedback'

const props = defineProps<{
  task: StoryboardTask
  isTaskActive: boolean
}>()

type StageTab = 'stage1' | 'deepseek'
type LogViewMode = 'readable' | 'raw'

interface CommandGroupItem {
  type: 'command_group'
  id: string
  items: StoryboardExecutionEvent[]
  runningItem: StoryboardExecutionEvent | null
  errorCount: number
}

interface SingleEventItem {
  type: 'event'
  id: string
  event: StoryboardExecutionEvent
}

type DisplayFeedItem = CommandGroupItem | SingleEventItem

const isCliTask = computed(() =>
  Boolean(props.task.stage1_provider && props.task.stage1_provider !== 'upload'),
)

const isStage1Status = computed(() =>
  ['stage1_queued', 'stage1_running', 'stage1_validating', 'stage1_ready'].includes(props.task.status),
)

const isStage1Running = computed(() =>
  ['stage1_queued', 'stage1_running', 'stage1_validating'].includes(props.task.status),
)

const isDeepSeekPhase = computed(() =>
  !isStage1Status.value && (
    ['queued', 'running', 'needs_review', 'succeeded'].includes(props.task.status)
    || Boolean(props.task.stage1_exists)
    || props.task.total_batches > 0
  ),
)

// Active tab & view mode
const activeTab = ref<StageTab>(isCliTask.value && isStage1Status.value ? 'stage1' : 'deepseek')
const userPinnedTab = ref(false)
const viewMode = ref<LogViewMode>('readable')
const expandedGroups = ref<Record<string, boolean>>({})
const expandedNotices = ref<Record<string, boolean>>({})
const expandedCommands = ref<Record<string, boolean>>({})

// Auto-scroll state
const feedContainer = ref<HTMLElement>()
const autoFollow = ref(true)
const copied = ref(false)

// Live elapsed timer for Stage 1 active run
const nowTick = ref(Date.now())
let clockTimer: number | null = null

function stopClockTimer() {
  if (clockTimer !== null) {
    window.clearInterval(clockTimer)
    clockTimer = null
  }
}

watch(isStage1Running, (running) => {
  if (running) {
    nowTick.value = Date.now()
    if (clockTimer === null) {
      clockTimer = window.setInterval(() => {
        nowTick.value = Date.now()
      }, 1000)
    }
  } else {
    stopClockTimer()
  }
}, { immediate: true })

onBeforeUnmount(() => {
  stopClockTimer()
})

// Reset tab preference when switching to another task
watch(() => props.task.id, () => {
  userPinnedTab.value = false
  activeTab.value = isCliTask.value && isStage1Status.value ? 'stage1' : 'deepseek'
  expandedGroups.value = {}
  expandedNotices.value = {}
  expandedCommands.value = {}
  autoFollow.value = true
})

// Auto-switch tab when task transitions from Stage 1 into DeepSeek
watch(() => props.task.status, (next, prev) => {
  if (!isCliTask.value) {
    activeTab.value = 'deepseek'
    return
  }
  const wasStage1 = ['stage1_queued', 'stage1_running', 'stage1_validating', 'stage1_ready'].includes(prev || '')
  const nowDeepSeek = ['queued', 'running', 'needs_review', 'succeeded'].includes(next)
  if (wasStage1 && nowDeepSeek) {
    activeTab.value = 'deepseek'
    userPinnedTab.value = false
    autoFollow.value = true
  } else if (!userPinnedTab.value) {
    activeTab.value = isStage1Status.value ? 'stage1' : 'deepseek'
  }
})

function selectTab(tab: StageTab) {
  activeTab.value = tab
  userPinnedTab.value = true
  autoFollow.value = true
  void scrollToBottom(false)
}

function toggleGroup(id: string) {
  expandedGroups.value[id] = !expandedGroups.value[id]
}

function toggleNotice(id: string) {
  expandedNotices.value[id] = !expandedNotices.value[id]
}

function toggleCommand(id: string) {
  expandedCommands.value[id] = !expandedCommands.value[id]
}

// Structured execution view (with graceful fallback for older tasks)
const executionView = computed<StoryboardExecutionView>(() => {
  if (props.task.execution_view) {
    return props.task.execution_view
  }
  const fallbackEvents: StoryboardExecutionEvent[] = (props.task.logs || []).map((line, idx) => ({
    id: `raw_${idx}`,
    kind: line.startsWith('[ERROR]') || line.startsWith('[STAGE1_ERROR]') ? 'error' : 'info',
    status: line.startsWith('[ERROR]') || line.startsWith('[STAGE1_ERROR]') ? 'error' : 'info',
    title: '执行日志',
    text: line,
  }))
  return {
    stage1: {
      events: isCliTask.value ? fallbackEvents : [],
      stats: { command_count: 0, agent_message_count: 0, reconnect_count: 0, usage: null },
      current_activity: null,
    },
    deepseek: {
      events: isCliTask.value ? [] : fallbackEvents,
      active_batches: [],
      current_activity: null,
    },
  }
})

// Group consecutive command events in Stage 1 so agent messages stand out cleanly
const stage1DisplayItems = computed<DisplayFeedItem[]>(() => {
  const source = executionView.value.stage1.events || []
  const result: DisplayFeedItem[] = []
  let cmdBuffer: StoryboardExecutionEvent[] = []

  const flushCommands = () => {
    if (!cmdBuffer.length) return
    const first = cmdBuffer[0]
    const runningItem = [...cmdBuffer].reverse().find(c => c.status === 'running') || null
    const errorCount = cmdBuffer.filter(c => c.status === 'error').length
    result.push({
      type: 'command_group',
      id: `cmd_grp_${first.id}`,
      items: cmdBuffer,
      runningItem,
      errorCount,
    })
    cmdBuffer = []
  }

  for (const ev of source) {
    if (ev.kind === 'command') {
      cmdBuffer.push(ev)
    } else {
      flushCommands()
      result.push({ type: 'event', id: ev.id, event: ev })
    }
  }
  flushCommands()
  return result
})

const deepseekEvents = computed(() => executionView.value.deepseek.events || [])
const activeBatches = computed(() => executionView.value.deepseek.active_batches || [])

const stage1DurationSeconds = computed<number | null>(() => {
  const summary = props.task.stage1_summary as Record<string, unknown> | null | undefined
  if (summary && typeof summary.duration_seconds === 'number') {
    return summary.duration_seconds
  }
  return null
})

const liveElapsedLabel = computed(() => {
  if (!props.task.started_at || !isStage1Running.value) return ''
  const startedMs = Date.parse(props.task.started_at)
  if (Number.isNaN(startedMs)) return ''
  const sec = Math.max(0, Math.floor((nowTick.value - startedMs) / 1000))
  return formatElapsed(sec)
})

function formatElapsed(totalSeconds: number) {
  const rounded = Math.max(0, Math.round(totalSeconds))
  const m = Math.floor(rounded / 60)
  const s = rounded % 60
  if (m === 0) return `${s}s`
  return `${m}m${String(s).padStart(2, '0')}s`
}

function formatTokenCount(n: number) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`
  return String(n)
}

const stage1Usage = computed(() => executionView.value.stage1.stats?.usage || null)
const stage1CacheRate = computed(() => {
  const u = stage1Usage.value
  if (!u || !u.input_tokens) return null
  return Math.round((u.cached_input_tokens / u.input_tokens) * 100)
})

const progressPercent = computed(() => {
  const total = props.task.total_batches || 0
  if (!total) return 0
  return Math.min(100, Math.round(((props.task.completed_batches || 0) / total) * 100))
})

// Pipeline steps
interface StepItem {
  key: string
  label: string
  sublabel: string
  state: 'done' | 'active' | 'waiting' | 'error' | 'pending'
}

const pipelineSteps = computed<StepItem[]>(() => {
  const t = props.task
  const steps: StepItem[] = []

  if (isCliTask.value) {
    let s1State: StepItem['state'] = 'pending'
    let s1Sub = t.stage1_provider || 'codex'
    if (t.status === 'stage1_queued') {
      s1State = 'waiting'
      s1Sub = '排队中'
    } else if (t.status === 'stage1_running') {
      s1State = 'active'
      s1Sub = liveElapsedLabel.value ? `第 ${Math.max(1, t.stage1_attempts || 1)} 轮 · ${liveElapsedLabel.value}` : `第 ${Math.max(1, t.stage1_attempts || 1)} 轮`
    } else if (t.status === 'stage1_validating') {
      s1State = 'active'
      s1Sub = '强校验中'
    } else if (t.status === 'failed' && !t.stage1_exists) {
      s1State = 'error'
      s1Sub = '策划失败'
    } else if (t.status === 'cancelled' && !t.stage1_exists) {
      s1State = 'waiting'
      s1Sub = '已取消'
    } else if (t.stage1_exists || isDeepSeekPhase.value || t.status === 'stage1_ready') {
      s1State = 'done'
      s1Sub = stage1DurationSeconds.value != null
        ? `${t.shots_count} 镜 · ${formatElapsed(stage1DurationSeconds.value)}`
        : `${t.shots_count} 镜 · 已完成`
    }
    steps.push({ key: 'stage1', label: 'Stage 1 本地 CLI', sublabel: s1Sub, state: s1State })

    if (!t.auto_continue_deepseek || t.status === 'stage1_ready') {
      let confirmState: StepItem['state'] = 'pending'
      let confirmSub = '人工确认'
      if (t.status === 'stage1_ready') {
        confirmState = 'waiting'
        confirmSub = '待确认继续'
      } else if (isDeepSeekPhase.value) {
        confirmState = 'done'
        confirmSub = '已放行'
      }
      steps.push({ key: 'confirm', label: '人工确认', sublabel: confirmSub, state: confirmState })
    }
  }

  // DeepSeek stage
  let dsState: StepItem['state'] = 'pending'
  let dsSub = t.total_batches ? `共 ${t.total_batches} 批` : '待开始'
  if (t.status === 'queued') {
    dsState = 'waiting'
    dsSub = t.waiting_for_off_peak ? '等空闲时段' : '排队中'
  } else if (t.status === 'running') {
    dsState = 'active'
    dsSub = `${t.completed_batches}/${t.total_batches || 0} 批 (${progressPercent.value}%)`
  } else if (t.status === 'needs_review') {
    dsState = t.error_count > 0 ? 'waiting' : 'done'
    dsSub = t.error_count > 0 ? `${t.error_count} 个 QA 异常` : `${t.completed_batches}/${t.total_batches} 批完成`
  } else if (t.status === 'succeeded') {
    dsState = 'done'
    dsSub = `${t.completed_batches}/${t.total_batches} 批完成`
  } else if (t.status === 'failed' && (!isCliTask.value || t.stage1_exists)) {
    dsState = 'error'
    dsSub = `失败 (${t.completed_batches}/${t.total_batches || 0})`
  } else if (t.status === 'cancelled' && (!isCliTask.value || t.stage1_exists)) {
    dsState = 'waiting'
    dsSub = '已取消'
  }
  steps.push({ key: 'deepseek', label: 'DeepSeek 生成', sublabel: dsSub, state: dsState })

  // Import stage
  let impState: StepItem['state'] = 'pending'
  let impSub = t.auto_import ? '自动入库' : '手动入库'
  if (t.status === 'succeeded' && t.book_id) {
    impState = 'done'
    impSub = '已入库分镜'
  } else if (t.status === 'needs_review') {
    impState = 'waiting'
    impSub = '待确认导入'
  }
  steps.push({ key: 'import', label: '分镜入库', sublabel: impSub, state: impState })

  return steps
})

// Live activity banner
const currentActivity = computed(() => {
  if (isStage1Status.value) {
    return executionView.value.stage1.current_activity
  }
  return executionView.value.deepseek.current_activity
})

// Auto-scroll handling
function onFeedScroll() {
  const el = feedContainer.value
  if (!el) return
  const distanceToBottom = el.scrollHeight - el.scrollTop - el.clientHeight
  autoFollow.value = distanceToBottom < 36
}

async function scrollToBottom(smooth = true) {
  await nextTick()
  const el = feedContainer.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  autoFollow.value = true
}

watch(
  () => [
    activeTab.value,
    viewMode.value,
    stage1DisplayItems.value.length,
    deepseekEvents.value.length,
    props.task.logs.length,
    executionView.value.stage1.stats.command_count,
  ],
  () => {
    if (autoFollow.value) {
      void scrollToBottom(false)
    }
  },
  { flush: 'post' },
)

async function copyLogs() {
  const text = (props.task.logs || []).join('\n')
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    copied.value = true
    showToast({ title: '已复制执行日志', tone: 'success' })
    window.setTimeout(() => { copied.value = false }, 1600)
  } catch {
    showToast({ title: '复制失败，请手动选择文本', tone: 'warning' })
  }
}

function cleanLogPrefix(text: string) {
  return text.replace(/^\[[A-Z0-9_]+\]\s*/, '')
}
</script>

<template>
  <div class="exec-view">
    <!-- ① 两阶段流水线步进条 -->
    <section class="exec-card stepper-card" aria-label="执行阶段总览">
      <ol class="pipeline-stepper">
        <li
          v-for="(step, idx) in pipelineSteps"
          :key="step.key"
          class="step-node"
          :class="step.state"
        >
          <div class="step-dot">
            <Check v-if="step.state === 'done'" :size="12" aria-hidden="true" />
            <LoaderCircle v-else-if="step.state === 'active'" class="spin" :size="12" aria-hidden="true" />
            <AlertCircle v-else-if="step.state === 'error'" :size="12" aria-hidden="true" />
            <Clock v-else-if="step.state === 'waiting'" :size="12" aria-hidden="true" />
            <span v-else>{{ idx + 1 }}</span>
          </div>
          <div class="step-copy">
            <strong>{{ step.label }}</strong>
            <small>{{ step.sublabel }}</small>
          </div>
          <span v-if="idx < pipelineSteps.length - 1" class="step-line" aria-hidden="true" />
        </li>
      </ol>

      <!-- ② 当前实时动态条 + 进度条 -->
      <div
        v-if="currentActivity"
        class="live-banner"
        :class="[currentActivity.kind, { pulse: isTaskActive }]"
        role="status"
      >
        <div class="live-main">
          <LoaderCircle v-if="isTaskActive" class="spin live-icon" :size="15" aria-hidden="true" />
          <Clock v-else-if="currentActivity.kind === 'waiting_off_peak' || currentActivity.kind === 'ready'" class="live-icon" :size="15" aria-hidden="true" />
          <Info v-else class="live-icon" :size="15" aria-hidden="true" />
          <div class="live-text">
            <strong>{{ currentActivity.label }}</strong>
            <span v-if="currentActivity.detail" class="live-detail">{{ currentActivity.detail }}</span>
          </div>
        </div>
        <div class="live-right">
          <span v-if="isStage1Running && liveElapsedLabel" class="live-pill">
            已运行 {{ liveElapsedLabel }}
          </span>
          <span v-if="isStage1Running && executionView.stage1.stats.command_count > 0" class="live-pill subtle">
            {{ executionView.stage1.stats.command_count }} 次工具调用
          </span>
          <span v-if="!isStage1Status && task.total_batches > 0" class="live-pill">
            {{ task.completed_batches }} / {{ task.total_batches }} 批（{{ progressPercent }}%）
          </span>
        </div>
      </div>

      <!-- 活跃批次胶囊（DeepSeek 并发时显示） -->
      <div v-if="task.status === 'running' && activeBatches.length" class="active-batch-strip">
        <span
          v-for="b in activeBatches"
          :key="b.batch_id"
          class="active-batch-pill"
        >
          <LoaderCircle class="spin" :size="11" aria-hidden="true" />
          <strong>{{ b.batch_id }}</strong>
          <span>{{ b.shot_range }}（{{ b.shot_count }}镜）</span>
          <em v-if="b.tier" class="tier-tag" :class="b.tier">{{ b.tier.toUpperCase() }}</em>
        </span>
      </div>

      <div class="progress-wrap">
        <progress v-if="isStage1Running && !task.total_batches" class="indeterminate-bar" />
        <progress v-else-if="task.total_batches > 0" :value="task.completed_batches" :max="task.total_batches" />
      </div>

      <!-- 插槽：由父组件渲染指标、横幅与操作按钮 -->
      <slot name="controls" />
    </section>

    <slot name="middle" />

    <!-- ③ 分阶段执行过程面板 -->
    <section class="exec-card feed-card">
      <div class="feed-toolbar">
        <div class="stage-tabs" role="tablist" aria-label="执行阶段日志">
          <button
            v-if="isCliTask"
            type="button"
            role="tab"
            class="stage-tab"
            :class="{ active: activeTab === 'stage1' }"
            :aria-selected="activeTab === 'stage1'"
            @click="selectTab('stage1')"
          >
            <Bot :size="13" aria-hidden="true" />
            <span>Stage 1 · 本地 CLI</span>
            <span
              v-if="task.stage1_exists || isDeepSeekPhase"
              class="tab-badge done"
            >已完成</span>
            <span v-else-if="isStage1Running" class="tab-badge running">进行中</span>
            <span v-else-if="task.status === 'stage1_ready'" class="tab-badge warn">待确认</span>
          </button>

          <button
            type="button"
            role="tab"
            class="stage-tab"
            :class="{ active: activeTab === 'deepseek' }"
            :aria-selected="activeTab === 'deepseek'"
            @click="selectTab('deepseek')"
          >
            <Layers :size="13" aria-hidden="true" />
            <span>DeepSeek 生成</span>
            <span v-if="task.status === 'running'" class="tab-badge running">
              {{ task.completed_batches }}/{{ task.total_batches || 0 }}
            </span>
            <span v-else-if="task.status === 'succeeded'" class="tab-badge done">已完成</span>
            <span v-else-if="task.status === 'queued'" class="tab-badge warn">
              {{ task.waiting_for_off_peak ? '等空闲' : '排队中' }}
            </span>
            <span v-else-if="isStage1Status" class="tab-badge pending">待开始</span>
          </button>
        </div>

        <div class="toolbar-actions">
          <div class="mode-switch" role="group" aria-label="日志视图切换">
            <button
              type="button"
              class="mode-btn"
              :class="{ active: viewMode === 'readable' }"
              @click="viewMode = 'readable'"
            >
              可读视图
            </button>
            <button
              type="button"
              class="mode-btn"
              :class="{ active: viewMode === 'raw' }"
              @click="viewMode = 'raw'"
            >
              <Terminal :size="12" aria-hidden="true" /> 原始日志
            </button>
          </div>

          <button
            v-if="task.logs.length"
            type="button"
            class="icon-action"
            title="复制日志"
            @click="copyLogs"
          >
            <Check v-if="copied" :size="13" aria-hidden="true" />
            <Copy v-else :size="13" aria-hidden="true" />
          </button>

          <a
            v-if="task.cli_log_exists"
            class="icon-action"
            :href="storyboardTaskCliLogUrl(task.id)"
            download
            title="下载完整 CLI 原始日志 (cli_output.log)"
          >
            <ArrowDownToLine :size="13" aria-hidden="true" />
          </a>
        </div>
      </div>

      <!-- 主内容滚动区 -->
      <div class="feed-viewport-wrap">
        <div
          ref="feedContainer"
          class="feed-viewport"
          :class="{ raw: viewMode === 'raw' }"
          @scroll="onFeedScroll"
        >
          <!-- 原始日志模式 -->
          <pre v-if="viewMode === 'raw'" class="raw-log-box">{{ task.logs.length ? task.logs.join('\n') : '暂无执行日志…' }}</pre>

          <!-- 可读视图：Stage 1 本地 CLI -->
          <template v-else-if="activeTab === 'stage1'">
            <div v-if="!stage1DisplayItems.length" class="feed-empty">
              <LoaderCircle v-if="isStage1Running" class="spin" :size="15" aria-hidden="true" />
              <span>{{ isStage1Running ? '正在等待本地 CLI 输出…' : '暂无 Stage 1 执行记录' }}</span>
            </div>

            <div v-else class="timeline-list">
              <template v-for="item in stage1DisplayItems" :key="item.id">
                <!-- 连续命令自动折叠组（默认折叠，突出助手汇报） -->
                <div
                  v-if="item.type === 'command_group'"
                  class="cmd-group"
                  :class="{ running: Boolean(item.runningItem), expanded: Boolean(expandedGroups[item.id]) }"
                >
                  <button
                    type="button"
                    class="cmd-group-toggle"
                    @click="toggleGroup(item.id)"
                  >
                    <ChevronDown v-if="expandedGroups[item.id]" :size="14" aria-hidden="true" />
                    <ChevronRight v-else :size="14" aria-hidden="true" />
                    <LoaderCircle v-if="item.runningItem" class="spin cmd-icon running" :size="13" aria-hidden="true" />
                    <Wrench v-else class="cmd-icon" :size="13" aria-hidden="true" />
                    <span class="cmd-group-summary">
                      <template v-if="item.runningItem">
                        正在执行本地脚本（第 {{ item.items.length }} 步）：<code>{{ item.runningItem.title }}</code>
                      </template>
                      <template v-else>
                        已执行 {{ item.items.length }} 条本地脚本
                        <template v-if="item.errorCount > 0">（{{ item.errorCount }} 条非零退出）</template>
                      </template>
                    </span>
                    <span class="cmd-group-hint">{{ expandedGroups[item.id] ? '收起' : '展开详情' }}</span>
                  </button>

                  <ul v-if="expandedGroups[item.id]" class="cmd-sublist">
                    <li
                      v-for="cmd in item.items"
                      :key="cmd.id"
                      class="cmd-subitem"
                      :class="cmd.status"
                    >
                      <button
                        type="button"
                        class="cmd-subitem-head"
                        @click="toggleCommand(cmd.id)"
                      >
                        <LoaderCircle v-if="cmd.status === 'running'" class="spin" :size="12" aria-hidden="true" />
                        <AlertCircle v-else-if="cmd.status === 'error'" :size="12" aria-hidden="true" />
                        <CheckCircle2 v-else :size="12" aria-hidden="true" />
                        <span class="cmd-index">#{{ cmd.meta?.index ?? '' }}</span>
                        <code class="cmd-title">{{ cmd.title }}</code>
                        <span v-if="cmd.exit_code != null" class="cmd-exit">exit {{ cmd.exit_code }}</span>
                      </button>
                      <div v-if="expandedCommands[cmd.id]" class="cmd-detail">
                        <pre class="cmd-code">{{ cmd.text }}</pre>
                        <pre v-if="cmd.output" class="cmd-output">{{ cmd.output }}</pre>
                      </div>
                    </li>
                  </ul>
                </div>

                <!-- 助手汇报卡片（核心高亮展示） -->
                <article
                  v-else-if="item.event.kind === 'agent'"
                  class="agent-card"
                >
                  <header class="agent-card-head">
                    <Bot :size="14" aria-hidden="true" />
                    <strong>助手汇报</strong>
                    <span v-if="item.event.meta?.phase" class="agent-phase">{{ item.event.meta.phase }}</span>
                  </header>
                  <div class="agent-card-body">{{ item.event.text }}</div>
                </article>

                <!-- 折叠的环境提示（如 Codex approval warning） -->
                <div
                  v-else-if="item.event.kind === 'notice'"
                  class="notice-fold"
                >
                  <button type="button" class="notice-toggle" @click="toggleNotice(item.id)">
                    <ChevronDown v-if="expandedNotices[item.id]" :size="13" aria-hidden="true" />
                    <ChevronRight v-else :size="13" aria-hidden="true" />
                    <Info :size="13" aria-hidden="true" />
                    <span>{{ item.event.title }}</span>
                    <small>{{ expandedNotices[item.id] ? '收起' : '点击查看' }}</small>
                  </button>
                  <pre v-if="expandedNotices[item.id]" class="notice-body">{{ item.event.text }}</pre>
                </div>

                <!-- 警告（网络重连 / HTTPS 降级 / 校验未通过） -->
                <div
                  v-else-if="item.event.kind === 'warning'"
                  class="event-row warning"
                >
                  <AlertTriangle :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ item.event.title }}</strong>
                    <span>{{ item.event.text }}</span>
                  </div>
                </div>

                <!-- 错误 -->
                <div
                  v-else-if="item.event.kind === 'error'"
                  class="event-row error"
                >
                  <AlertCircle :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ item.event.title }}</strong>
                    <span>{{ cleanLogPrefix(item.event.text) }}</span>
                  </div>
                </div>

                <!-- 里程碑节点 -->
                <div
                  v-else
                  class="event-row milestone"
                  :class="item.event.status"
                >
                  <CheckCircle2 v-if="item.event.status === 'done'" :size="14" aria-hidden="true" />
                  <FileCode2 v-else :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ item.event.title }}</strong>
                    <span>{{ cleanLogPrefix(item.event.text) }}</span>
                  </div>
                </div>
              </template>

              <!-- Stage 1 Token 统计卡片 -->
              <div v-if="stage1Usage" class="usage-strip">
                <span>输入 Token：<strong>{{ formatTokenCount(stage1Usage.input_tokens) }}</strong></span>
                <span v-if="stage1CacheRate !== null">
                  缓存命中：<strong>{{ formatTokenCount(stage1Usage.cached_input_tokens) }}（{{ stage1CacheRate }}%）</strong>
                </span>
                <span>输出 Token：<strong>{{ formatTokenCount(stage1Usage.output_tokens) }}</strong></span>
                <span v-if="executionView.stage1.stats.command_count">
                  脚本调用：<strong>{{ executionView.stage1.stats.command_count }} 次</strong>
                </span>
              </div>
            </div>
          </template>

          <!-- 可读视图：DeepSeek 分镜生成 -->
          <template v-else>
            <div v-if="!deepseekEvents.length" class="feed-empty">
              <Clock v-if="isStage1Status" :size="15" aria-hidden="true" />
              <LoaderCircle v-else-if="task.status === 'running'" class="spin" :size="15" aria-hidden="true" />
              <span>
                {{
                  isStage1Status
                    ? (task.auto_continue_deepseek
                        ? '等待 Stage 1 校验通过后自动进入 DeepSeek 生成…'
                        : 'Stage 1 完成后，确认即可启动 DeepSeek 分镜生成。')
                    : '暂无 DeepSeek 执行日志…'
                }}
              </span>
            </div>

            <div v-else class="timeline-list">
              <template v-for="ev in deepseekEvents" :key="ev.id">
                <div
                  v-if="ev.kind === 'batch'"
                  class="batch-row"
                  :class="ev.status"
                >
                  <LoaderCircle v-if="ev.status === 'running'" class="spin" :size="14" aria-hidden="true" />
                  <CheckCircle2 v-else :size="14" aria-hidden="true" />
                  <div class="batch-row-main">
                    <strong>{{ ev.title }}</strong>
                    <small v-if="ev.meta?.model">{{ ev.meta.model }}</small>
                    <small v-else-if="ev.meta?.summary">{{ ev.meta.summary }}</small>
                  </div>
                  <span
                    v-if="ev.meta?.tier"
                    class="tier-tag"
                    :class="String(ev.meta.tier)"
                  >
                    {{ String(ev.meta.tier).toUpperCase() }}
                  </span>
                </div>

                <div
                  v-else-if="ev.kind === 'warning'"
                  class="event-row warning"
                >
                  <AlertTriangle :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ ev.title }}</strong>
                    <span>{{ cleanLogPrefix(ev.text) }}</span>
                  </div>
                </div>

                <div
                  v-else-if="ev.kind === 'error'"
                  class="event-row error"
                >
                  <AlertCircle :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ ev.title }}</strong>
                    <span>{{ cleanLogPrefix(ev.text) }}</span>
                  </div>
                </div>

                <div
                  v-else
                  class="event-row milestone"
                  :class="ev.status"
                >
                  <CheckCircle2 v-if="ev.status === 'done'" :size="14" aria-hidden="true" />
                  <Layers v-else :size="14" aria-hidden="true" />
                  <div class="event-row-copy">
                    <strong>{{ ev.title }}</strong>
                    <span>{{ cleanLogPrefix(ev.text) }}</span>
                  </div>
                </div>
              </template>
            </div>
          </template>
        </div>

        <button
          v-if="!autoFollow"
          type="button"
          class="follow-fab"
          @click="scrollToBottom(true)"
        >
          <ArrowDown :size="13" aria-hidden="true" /> 回到最新
        </button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.exec-view {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  flex: 1;
}

.exec-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--line, #e2e8f0);
  border-radius: 10px;
  background: var(--surface, #fff);
}

.stepper-card {
  flex: none;
}

/* ① 流水线步进条 */
.pipeline-stepper {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  align-items: flex-start;
  gap: 6px;
}

.step-node {
  position: relative;
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.step-dot {
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11px;
  font-weight: 700;
  background: var(--surface-soft, #f1f5f9);
  color: var(--ink-soft, #64748b);
  border: 1.5px solid var(--line-strong, #cbd5e1);
}

.step-node.done .step-dot {
  background: #dcfce7;
  border-color: #22c55e;
  color: #15803d;
}

.step-node.active .step-dot {
  background: #dbeafe;
  border-color: #2563eb;
  color: #1d4ed8;
}

.step-node.waiting .step-dot {
  background: #fef3c7;
  border-color: #f59e0b;
  color: #b45309;
}

.step-node.error .step-dot {
  background: #fee2e2;
  border-color: #ef4444;
  color: #b91c1c;
}

.step-copy {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.step-copy strong {
  font-size: 12.5px;
  line-height: 1.25;
  color: var(--ink, #0f172a);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.step-node.pending .step-copy strong {
  color: var(--ink-soft, #64748b);
}

.step-copy small {
  font-size: 11px;
  color: var(--ink-soft, #64748b);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.step-line {
  flex: 1;
  min-width: 12px;
  height: 1.5px;
  background: var(--line, #e2e8f0);
  margin-left: 2px;
}

.step-node.done .step-line {
  background: #86efac;
}

/* ② 实时动态条 */
.live-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 12px;
  border-radius: 8px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  color: #1e3a8a;
}

.live-banner.warning,
.live-banner.waiting_off_peak,
.live-banner.ready {
  background: #fffbeb;
  border-color: #fde68a;
  color: #92400e;
}

.live-main {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.live-icon {
  flex: none;
  margin-top: 2px;
}

.live-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.live-text strong {
  font-size: 13px;
  line-height: 1.35;
}

.live-detail {
  font-size: 11.5px;
  opacity: 0.85;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.live-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.live-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  background: rgba(255, 255, 255, 0.8);
  color: inherit;
  border: 1px solid rgba(37, 99, 235, 0.2);
}

.live-pill.subtle {
  font-weight: 500;
  opacity: 0.9;
}

.active-batch-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.active-batch-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 9px;
  border-radius: 999px;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  font-size: 11.5px;
  color: #334155;
}

.tier-tag {
  font-style: normal;
  display: inline-block;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 700;
}

.tier-tag.pro {
  background: #ede9fe;
  color: #5b21b6;
}

.tier-tag.flash {
  background: #e0f2fe;
  color: #0369a1;
}

.progress-wrap progress {
  display: block;
  width: 100%;
  height: 7px;
  border-radius: 999px;
}

/* ③ 分阶段过程面板 */
.feed-card {
  flex: 1;
  min-height: 280px;
  padding: 0;
  gap: 0;
  overflow: hidden;
}

.feed-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border-bottom: 1px solid var(--line, #e2e8f0);
  background: var(--surface-soft, #f8fafc);
}

.stage-tabs {
  display: flex;
  align-items: center;
  gap: 6px;
}

.stage-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: 7px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--ink-soft, #64748b);
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.stage-tab:hover {
  background: rgba(15, 23, 42, 0.04);
  color: var(--ink, #0f172a);
}

.stage-tab.active {
  background: var(--surface, #fff);
  border-color: var(--line, #cbd5e1);
  color: var(--ink, #0f172a);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
}

.tab-badge {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
}

.tab-badge.done {
  background: #dcfce7;
  color: #166534;
}

.tab-badge.running {
  background: #dbeafe;
  color: #1d4ed8;
}

.tab-badge.warn {
  background: #fef3c7;
  color: #92400e;
}

.tab-badge.pending {
  background: #e2e8f0;
  color: #475569;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.mode-switch {
  display: inline-flex;
  padding: 2px;
  border-radius: 7px;
  background: #e2e8f0;
}

.mode-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  padding: 3px 8px;
  border-radius: 5px;
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}

.mode-btn.active {
  background: #fff;
  color: #0f172a;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.icon-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 6px;
  border: 1px solid var(--line, #cbd5e1);
  background: var(--surface, #fff);
  color: var(--ink-soft, #475569);
  cursor: pointer;
  text-decoration: none;
}

.icon-action:hover {
  background: var(--surface-soft, #f1f5f9);
  color: var(--ink, #0f172a);
}

.feed-viewport-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.feed-viewport {
  flex: 1;
  min-height: 220px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 12px 14px 16px;
  background: #fafbfc;
}

.feed-viewport.raw {
  padding: 0;
  background: #0f172a;
}

.raw-log-box {
  margin: 0;
  padding: 12px 14px;
  color: #e2e8f0;
  font-size: 11.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.feed-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 36px 12px;
  font-size: 12.5px;
  color: var(--ink-soft, #64748b);
}

.timeline-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

/* 助手汇报卡片（主角） */
.agent-card {
  border: 1px solid #dbeafe;
  border-left: 3px solid #2563eb;
  border-radius: 8px;
  background: #fff;
  padding: 10px 12px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
}

.agent-card-head {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
  color: #1d4ed8;
  font-size: 12px;
}

.agent-phase {
  padding: 1px 6px;
  border-radius: 999px;
  background: #eff6ff;
  color: #1d4ed8;
  font-size: 10.5px;
  font-weight: 500;
}

.agent-card-body {
  font-size: 13px;
  line-height: 1.6;
  color: var(--ink, #0f172a);
  white-space: pre-wrap;
  word-break: break-word;
}

/* 命令折叠组（默认收拢） */
.cmd-group {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #f8fafc;
}

.cmd-group.running {
  border-color: #93c5fd;
  background: #f0f7ff;
}

.cmd-group-toggle {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 10px;
  border: 0;
  background: transparent;
  color: #475569;
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.cmd-group-toggle:hover {
  color: #0f172a;
}

.cmd-icon {
  flex: none;
  color: #64748b;
}

.cmd-icon.running {
  color: #2563eb;
}

.cmd-group-summary {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cmd-group-summary code {
  font-size: 11.5px;
  color: #1e293b;
}

.cmd-group-hint {
  flex: none;
  font-size: 11px;
  color: #64748b;
}

.cmd-sublist {
  list-style: none;
  margin: 0;
  padding: 0 10px 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  border-top: 1px solid #e2e8f0;
  padding-top: 6px;
}

.cmd-subitem {
  border-radius: 6px;
  background: #fff;
  border: 1px solid #e2e8f0;
}

.cmd-subitem.error {
  border-color: #fecaca;
}

.cmd-subitem-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border: 0;
  background: transparent;
  font: inherit;
  font-size: 11.5px;
  color: #334155;
  text-align: left;
  cursor: pointer;
}

.cmd-subitem.done .cmd-subitem-head svg {
  color: #16a34a;
}

.cmd-subitem.running .cmd-subitem-head svg {
  color: #2563eb;
}

.cmd-subitem.error .cmd-subitem-head svg {
  color: #dc2626;
}

.cmd-index {
  flex: none;
  font-size: 11px;
  color: #94a3b8;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.cmd-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 11.5px;
}

.cmd-exit {
  flex: none;
  font-size: 10.5px;
  color: #64748b;
}

.cmd-detail {
  padding: 6px 8px 8px;
  border-top: 1px dashed #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.cmd-code,
.cmd-output {
  margin: 0;
  padding: 6px 8px;
  border-radius: 5px;
  font-size: 11px;
  line-height: 1.45;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 160px;
  overflow: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

.cmd-code {
  background: #0f172a;
  color: #e2e8f0;
}

.cmd-output {
  background: #f1f5f9;
  color: #334155;
}

/* 折叠环境提示 */
.notice-fold {
  border: 1px dashed #cbd5e1;
  border-radius: 7px;
  background: #f8fafc;
}

.notice-toggle {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 0;
  background: transparent;
  font: inherit;
  font-size: 11.5px;
  color: #64748b;
  cursor: pointer;
}

.notice-toggle small {
  margin-left: auto;
  font-size: 11px;
}

.notice-body {
  margin: 0;
  padding: 6px 10px 8px;
  border-top: 1px dashed #e2e8f0;
  font-size: 11px;
  line-height: 1.5;
  color: #475569;
  white-space: pre-wrap;
  word-break: break-word;
}

/* 里程碑 / 警告 / 错误行 */
.event-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 7px;
  font-size: 12px;
  line-height: 1.45;
}

.event-row svg {
  flex: none;
  margin-top: 2px;
}

.event-row-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.event-row-copy strong {
  font-size: 12px;
}

.event-row-copy span {
  font-size: 12px;
  word-break: break-word;
}

.event-row.milestone {
  background: #f1f5f9;
  color: #334155;
}

.event-row.milestone.done {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
}

.event-row.warning {
  background: #fffbeb;
  border: 1px solid #fde68a;
  color: #92400e;
}

.event-row.error {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #991b1b;
}

/* DeepSeek 批次行 */
.batch-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid #e2e8f0;
  font-size: 12.5px;
}

.batch-row.running {
  border-color: #93c5fd;
  background: #eff6ff;
}

.batch-row.running svg {
  color: #2563eb;
}

.batch-row.done svg {
  color: #16a34a;
}

.batch-row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.batch-row-main strong {
  font-size: 12.5px;
  color: #0f172a;
}

.batch-row-main small {
  font-size: 11px;
  color: #64748b;
}

/* Token 统计条 */
.usage-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 8px 12px;
  border-radius: 8px;
  background: #f1f5f9;
  font-size: 11.5px;
  color: #475569;
}

.usage-strip strong {
  color: #0f172a;
}

/* 回到底部浮动按钮 */
.follow-fab {
  position: absolute;
  right: 14px;
  bottom: 12px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: rgba(255, 255, 255, 0.95);
  color: #0f172a;
  font: inherit;
  font-size: 11.5px;
  font-weight: 600;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.12);
  cursor: pointer;
}

.follow-fab:hover {
  background: #fff;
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
