<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import {
  AlertTriangle, CheckCircle2, Clapperboard, Cpu, Film, Info, Link2,
  Mic, MicOff, Monitor, RefreshCw, X,
} from 'lucide-vue-next'
import type { BookDetails, ProductionAssociation, ShotImageConnection } from '../../api/shotBooks'
import { isDrawerBackdropClick } from '../../utils/dialog'
import { findShotsMissingPrompts, parseShotRangeInput } from '../../utils/shotBatchRange'
import { formatDuration } from '../../utils/time'
import SearchField from './SearchField.vue'

export interface BatchCreatePayload {
  shotIds?: string[]
  lowCpu: boolean
  useLinkedNarration: boolean
  linkProduction: boolean
}

const props = defineProps<{
  book: BookDetails
  busy: boolean
  assetBusy: boolean
  deleting: boolean
  dirty: boolean
  batchHasLoaded: boolean
  batchRefreshError: string
  batchResult: string
  connection: ShotImageConnection | null
  configLoading: boolean
  configError: string
  productionLink: ProductionAssociation | null | undefined
  productionLinkLoading: boolean
  productionLinkError: string
}>()

const emit = defineEmits<{
  close: []
  submit: [payload: BatchCreatePayload]
  openResolution: []
  retryConfig: []
  retryBatches: []
  retryProductionLink: []
  clearError: []
}>()

const dialog = ref<HTMLDialogElement>()
const scope = ref<'all' | 'selected'>('all')
const selectedShotIds = ref<string[]>([])
const shotQuery = ref('')
const selectedOnly = ref(false)
const rangeInput = ref('')
const rangeFeedback = ref('')
const rangeFeedbackTone = ref<'info' | 'error'>('info')
const useLinkedNarration = ref(false)
const linkBatchToProduction = ref(true)
const lowCpu = ref(false)

onMounted(() => {
  dialog.value?.showModal()
})

watch([scope, selectedShotIds, useLinkedNarration, linkBatchToProduction, lowCpu], () => {
  if (props.batchResult) emit('clearError')
})

const selectedSet = computed(() => new Set(selectedShotIds.value))

const targetShots = computed(() =>
  scope.value === 'all'
    ? props.book.shots
    : props.book.shots.filter(shot => selectedSet.value.has(shot.shot_id)),
)

const selectedCount = computed(() => targetShots.value.length)
const totalDurationSec = computed(() =>
  targetShots.value.reduce((sum, shot) => sum + Math.max(0, shot.duration_ms || 0), 0) / 1000,
)
const reuseShotCount = computed(() =>
  targetShots.value.filter(shot => shot.visual_source === 'reuse_shot').length,
)

const fullBatchScope = computed(() =>
  !!props.book.shots.length && selectedCount.value === props.book.shots.length,
)

const canUseLinkedNarration = computed(() =>
  scope.value === 'all' && !!props.book.voice_title,
)

const effectiveNarration = computed(() =>
  canUseLinkedNarration.value && useLinkedNarration.value,
)

const canLinkProduction = computed(() =>
  !!props.productionLink && !props.productionLink.published
  && !props.productionLink.batch_id && fullBatchScope.value,
)

const resolutionLabel = computed(() =>
  props.book.book.video_resolution?.replace('x', ' × ') || '跟随工作流',
)

const workflowReady = computed(() =>
  !props.configLoading && !props.configError
  && !!props.connection?.image_workflow_path && !!props.connection?.video_configured,
)

const missingPromptShotIds = computed(() => findShotsMissingPrompts(targetShots.value))

const blockingNotice = computed<{ text: string; action?: 'retry-config' | 'goto-comfy' } | null>(() => {
  if (props.dirty) return { text: '镜头工作台有未保存的修改，请先保存后再创建批次。' }
  if (props.configLoading) return { text: '正在读取云端生成配置…' }
  if (props.configError) return { text: props.configError, action: 'retry-config' }
  if (!props.connection?.image_workflow_path || !props.connection?.video_configured) {
    return { text: '批量生成需要先在云 GPU 设置中配置默认连接及其图片、视频工作流。', action: 'goto-comfy' }
  }
  if (missingPromptShotIds.value.length) {
    const preview = missingPromptShotIds.value.slice(0, 6).join('、')
    const suffix = missingPromptShotIds.value.length > 6 ? ` 等 ${missingPromptShotIds.value.length} 镜` : ''
    return { text: `所选范围有镜头缺少图片或视频提示词：${preview}${suffix}。请先在镜头工作台补齐。` }
  }
  return null
})

const canSubmit = computed(() =>
  !props.busy && !props.assetBusy && !props.deleting && !props.productionLinkLoading
  && props.batchHasLoaded && !props.batchRefreshError && !blockingNotice.value && selectedCount.value > 0,
)

const matchingShots = computed(() => {
  const term = shotQuery.value.trim().toLowerCase()
  return props.book.shots.filter(shot => {
    if (selectedOnly.value && !selectedSet.value.has(shot.shot_id)) return false
    if (!term) return true
    return [shot.shot_id, String(shot.shot_order), shot.visual_description, shot.reuse_shot_id]
      .some(value => value.toLowerCase().includes(term))
  })
})

const allMatchingSelected = computed(() =>
  !!matchingShots.value.length && matchingShots.value.every(shot => selectedSet.value.has(shot.shot_id)),
)

const footerSummary = computed(() => {
  if (!selectedCount.value) return '请至少选择 1 个镜头'
  const parts = [
    `共 ${selectedCount.value} 镜`,
    `约 ${formatDuration(totalDurationSec.value)}`,
    effectiveNarration.value ? '含配音' : '无音轨',
  ]
  if (lowCpu.value) parts.push('低 CPU')
  return parts.join(' · ')
})

function close() {
  if (!props.busy) dialog.value?.close()
}

function forceClose() {
  dialog.value?.close()
}

function toggleMatchingShots() {
  const ids = matchingShots.value.map(shot => shot.shot_id)
  if (allMatchingSelected.value) {
    const remove = new Set(ids)
    selectedShotIds.value = selectedShotIds.value.filter(id => !remove.has(id))
  } else {
    selectedShotIds.value = [...new Set([...selectedShotIds.value, ...ids])]
  }
}

function applyRangeSelection() {
  const result = parseShotRangeInput(rangeInput.value, props.book.shots)
  if (result.error) {
    rangeFeedback.value = result.error
    rangeFeedbackTone.value = 'error'
    return
  }
  const merged = new Set([...selectedShotIds.value, ...result.matchedIds])
  selectedShotIds.value = props.book.shots
    .filter(shot => merged.has(shot.shot_id))
    .map(shot => shot.shot_id)
  rangeFeedback.value = `已添加 ${result.matchedIds.length} 镜，当前共选 ${selectedShotIds.value.length} 镜`
  rangeFeedbackTone.value = 'info'
  rangeInput.value = ''
}

function clearSelectedShots() {
  selectedShotIds.value = []
  selectedOnly.value = false
  rangeFeedback.value = ''
}

function shotSourceTag(shot: BookDetails['shots'][number]) {
  if (shot.visual_source === 'reuse_shot') {
    return shot.reuse_shot_id ? `复用 ${shot.reuse_shot_id}` : '复用镜头'
  }
  if (shot.visual_source === 'source_asset') return '外部素材'
  return ''
}

function submit() {
  if (!canSubmit.value) return
  emit('submit', {
    shotIds: scope.value === 'selected' ? [...selectedShotIds.value] : undefined,
    lowCpu: lowCpu.value,
    useLinkedNarration: effectiveNarration.value,
    linkProduction: canLinkProduction.value && linkBatchToProduction.value,
  })
}

defineExpose({ close, forceClose })
</script>

<template>
  <dialog
    ref="dialog"
    class="batch-create-drawer taf-drawer"
    aria-labelledby="create-batch-title"
    @cancel.prevent="close"
    @click.self="isDrawerBackdropClick($event) && close()"
    @close="emit('close')"
  >
    <header class="drawer-header taf-drawer-header">
      <div>
        <h2 id="create-batch-title">创建批次</h2>
        <p>{{ book.book.project_title }} · 先生成并归档图片，再生成视频和合并成片。</p>
      </div>
      <button type="button" class="drawer-close" aria-label="关闭创建批次" :disabled="busy" autofocus @click="close">
        <X :size="18" aria-hidden="true" />
      </button>
    </header>

    <form id="create-shot-batch" class="drawer-body" @submit.prevent="submit">
      <!-- 顶部批次摘要 -->
      <section class="summary-grid" aria-label="批次配置摘要">
        <div class="summary-card">
          <span class="summary-label"><Clapperboard :size="13" aria-hidden="true" /> 镜头与片长</span>
          <strong class="summary-value">
            {{ selectedCount }} 镜 · {{ formatDuration(totalDurationSec) }}
          </strong>
          <small v-if="reuseShotCount" class="summary-sub">含 {{ reuseShotCount }} 镜复用源图</small>
          <small v-else class="summary-sub">共 {{ book.shots.length }} 镜可选</small>
        </div>

        <div class="summary-card">
          <span class="summary-label"><Monitor :size="13" aria-hidden="true" /> 视频分辨率</span>
          <strong class="summary-value">{{ resolutionLabel }}</strong>
          <button type="button" class="inline-link" :disabled="busy" @click="emit('openResolution')">
            修改分辨率
          </button>
        </div>

        <div class="summary-card">
          <span class="summary-label"><Film :size="13" aria-hidden="true" /> 云端工作流</span>
          <strong v-if="configLoading" class="summary-value muted">读取中…</strong>
          <strong v-else-if="workflowReady" class="summary-value status-ready">
            <CheckCircle2 :size="14" aria-hidden="true" /> 端口 {{ connection?.port }} 就绪
          </strong>
          <strong v-else class="summary-value status-warn">
            <AlertTriangle :size="14" aria-hidden="true" /> {{ configError ? '读取失败' : '未配置完成' }}
          </strong>
          <RouterLink v-if="!configLoading && !configError && !workflowReady" class="inline-link" to="/settings/cloud-gpu#comfyui">
            前往配置
          </RouterLink>
          <button v-else-if="configError" type="button" class="inline-link" @click="emit('retryConfig')">
            重新读取
          </button>
          <small v-else class="summary-sub">图片 + 图生视频</small>
        </div>
      </section>

      <!-- ① 生成范围 -->
      <fieldset class="section-block" :disabled="busy">
        <legend class="section-title">生成范围</legend>
        <div class="scope-switch" role="group" aria-label="生成范围选择">
          <button
            type="button"
            class="scope-option"
            :aria-pressed="scope === 'all'"
            @click="scope = 'all'"
          >
            <strong>全部 {{ book.shots.length }} 镜</strong>
            <small>按时间线完整生成并合并成片</small>
          </button>
          <button
            type="button"
            class="scope-option"
            :aria-pressed="scope === 'selected'"
            @click="scope = 'selected'"
          >
            <strong>选择镜头</strong>
            <small>{{ scope === 'selected' && selectedShotIds.length ? `已选 ${selectedShotIds.length} 镜` : '自由勾选片段或试跑镜头' }}</small>
          </button>
        </div>

        <div v-if="scope === 'selected'" class="shot-picker">
          <div class="picker-search-row">
            <SearchField v-model="shotQuery" label="搜索批次镜头" placeholder="搜索编号或画面描述" />
          </div>

          <div class="range-bar">
            <input
              v-model="rangeInput"
              type="text"
              class="range-input"
              aria-label="按区间快速勾选"
              placeholder="区间快选，如 1-20 或 S001-S020"
              @keydown.enter.prevent="applyRangeSelection"
            >
            <button type="button" class="picker-btn" :disabled="busy || !rangeInput.trim()" @click="applyRangeSelection">
              添加区间
            </button>
          </div>
          <p v-if="rangeFeedback" class="range-feedback" :class="rangeFeedbackTone" role="status">
            {{ rangeFeedback }}
          </p>

          <div class="picker-toolbar">
            <span class="picker-count">已选 <strong>{{ selectedShotIds.length }}</strong> / {{ book.shots.length }} 镜</span>
            <div class="picker-actions">
              <button
                type="button"
                class="picker-btn"
                :aria-pressed="selectedOnly"
                :disabled="!selectedShotIds.length && !selectedOnly"
                @click="selectedOnly = !selectedOnly"
              >
                仅看已选
              </button>
              <button
                type="button"
                class="picker-btn"
                :disabled="busy || !matchingShots.length"
                @click="toggleMatchingShots"
              >
                {{ allMatchingSelected ? '取消当前' : '全选当前' }}
              </button>
              <button
                type="button"
                class="picker-btn"
                :disabled="busy || !selectedShotIds.length"
                @click="clearSelectedShots"
              >
                清空
              </button>
            </div>
          </div>

          <p v-if="!matchingShots.length" class="picker-empty">
            {{ selectedOnly ? '尚未选择镜头，请取消「仅看已选」后勾选。' : '没有匹配的镜头' }}
          </p>
          <div v-else class="shot-options" role="group" aria-label="可选镜头列表">
            <label v-for="shot in matchingShots" :key="shot.shot_id" class="shot-option-row" :class="{ checked: selectedSet.has(shot.shot_id) }">
              <input v-model="selectedShotIds" type="checkbox" :value="shot.shot_id" :disabled="busy">
              <span class="shot-option-body">
                <span class="shot-option-head">
                  <strong>{{ shot.shot_id }}</strong>
                  <span v-if="shotSourceTag(shot)" class="mini-tag">{{ shotSourceTag(shot) }}</span>
                  <small class="shot-dur">{{ (shot.duration_ms / 1000).toFixed(1).replace(/\.0$/, '') }}s</small>
                </span>
                <span class="shot-option-desc">{{ shot.visual_description || '未填写画面描述' }}</span>
              </span>
            </label>
          </div>
        </div>
      </fieldset>

      <!-- ② 成片音频 -->
      <section class="section-block" aria-label="成片音频">
        <div class="section-title">成片音频</div>
        <label
          v-if="book.voice_title"
          class="option-card"
          :class="{ active: effectiveNarration, disabled: !canUseLinkedNarration || busy }"
        >
          <input
            v-model="useLinkedNarration"
            type="checkbox"
            :disabled="!canUseLinkedNarration || busy"
          >
          <span class="option-card-body">
            <span class="option-card-head">
              <component :is="effectiveNarration ? Mic : MicOff" :size="15" aria-hidden="true" />
              <strong>混入关联配音 · {{ book.voice_title }}</strong>
              <span v-if="book.voice_duration" class="mini-tag">{{ formatDuration(book.voice_duration) }}</span>
            </span>
            <small v-if="!canUseLinkedNarration">
              仅「全部镜头」批次支持混入完整关联配音；当前将导出无音轨 MP4。
            </small>
            <small v-else-if="effectiveNarration">
              合并时自动归档并混入完整配音，导出含配音的 30 fps MP4。
            </small>
            <small v-else>
              默认不混入配音，导出无音轨 MP4；勾选后将在成片中合入此配音。
            </small>
          </span>
        </label>
        <div v-else class="status-card muted-card">
          <MicOff :size="15" aria-hidden="true" />
          <div>
            <strong>导出无音轨 MP4</strong>
            <p>当前分镜未关联配音任务，合并时仅导出画面轨道。</p>
          </div>
        </div>
      </section>

      <!-- ③ 视频制作关联 -->
      <section class="section-block" aria-label="视频制作关联">
        <div class="section-title">视频制作关联</div>

        <div v-if="productionLinkLoading" class="status-card muted-card" role="status">
          <RefreshCw :size="15" class="spin" aria-hidden="true" />
          <div><p>正在读取视频制作关联状态…</p></div>
        </div>

        <div v-else-if="productionLinkError" class="status-card warn-card" role="status">
          <AlertTriangle :size="15" aria-hidden="true" />
          <div class="status-card-content">
            <p>{{ productionLinkError }}</p>
            <button type="button" class="inline-link" @click="emit('retryProductionLink')">重试</button>
          </div>
        </div>

        <label
          v-else-if="canLinkProduction && productionLink"
          class="option-card"
          :class="{ active: linkBatchToProduction, disabled: busy }"
        >
          <input v-model="linkBatchToProduction" type="checkbox" :disabled="busy">
          <span class="option-card-body">
            <span class="option-card-head">
              <Link2 :size="15" aria-hidden="true" />
              <strong>关联到「{{ productionLink.title }}」</strong>
            </span>
            <small>提交后自动同步排队、生成与合并状态到制作管理。</small>
          </span>
        </label>

        <div v-else class="status-card muted-card">
          <Link2 :size="15" aria-hidden="true" />
          <div class="status-card-content">
            <p v-if="!productionLink">当前分镜尚未关联视频制作记录。</p>
            <p v-else-if="productionLink.published">「{{ productionLink.title }}」已发布，不自动覆盖关联。</p>
            <p v-else-if="productionLink.batch_id">
              「{{ productionLink.title }}」已关联批次 <code>{{ productionLink.batch_id }}</code>。
            </p>
            <p v-else>「{{ productionLink.title }}」需要包含全部镜头的批次才能自动推进制作状态。</p>
            <RouterLink v-if="productionLink?.batch_id" class="inline-link" to="/video-productions" @click="close">
              前往制作管理更换
            </RouterLink>
          </div>
        </div>
      </section>

      <!-- ④ 转码与合并规则 -->
      <section class="section-block" aria-label="转码与合并规则">
        <div class="section-title">转码与合并规则</div>
        <label class="option-card" :class="{ active: lowCpu, disabled: busy }">
          <input v-model="lowCpu" type="checkbox" :disabled="busy">
          <span class="option-card-body">
            <span class="option-card-head">
              <Cpu :size="15" aria-hidden="true" />
              <strong>降低本地转码 CPU 占用</strong>
              <span v-if="lowCpu" class="mini-tag accent">低 CPU 模式</span>
            </span>
            <small>限制 FFmpeg 并发线程以减少电脑卡顿，导出耗时可能会增加。</small>
          </span>
        </label>
        <div class="status-card muted-card rule-card">
          <Info :size="15" aria-hidden="true" />
          <div>
            <strong>合并与时长规则</strong>
            <p>
              图片全部归档后再自动生成视频。合并时按分镜时间线裁切至 30 fps，
              <template v-if="effectiveNarration">
                并混入关联配音「{{ book.voice_title }}」，最终导出含配音 MP4。
              </template>
              <template v-else>
                最终导出无音轨 MP4。
              </template>
            </p>
          </div>
        </div>
      </section>

      <!-- 提交前预检告警 -->
      <div v-if="blockingNotice" class="alert-banner warn" role="status">
        <AlertTriangle :size="16" aria-hidden="true" />
        <div class="alert-body">
          <p>{{ blockingNotice.text }}</p>
          <button v-if="blockingNotice.action === 'retry-config'" type="button" class="inline-link" @click="emit('retryConfig')">
            重新读取配置
          </button>
          <RouterLink v-else-if="blockingNotice.action === 'goto-comfy'" class="inline-link" to="/settings/cloud-gpu#comfyui" @click="close">
            前往 ComfyUI 生成配置
          </RouterLink>
        </div>
      </div>

      <div v-if="batchResult || batchRefreshError" class="alert-banner error" role="alert">
        <AlertTriangle :size="16" aria-hidden="true" />
        <div class="alert-body">
          <p>{{ batchResult || batchRefreshError }}</p>
          <button v-if="batchRefreshError" type="button" class="inline-link" @click="emit('retryBatches')">重试</button>
        </div>
      </div>
    </form>

    <footer class="drawer-footer">
      <div class="footer-summary" :class="{ empty: !selectedCount }">
        {{ footerSummary }}
      </div>
      <div class="footer-actions">
        <button type="button" :disabled="busy" @click="close">取消</button>
        <button form="create-shot-batch" type="submit" class="btn-primary" :disabled="!canSubmit">
          {{ busy ? '正在提交…' : `提交 ${selectedCount} 镜到队列` }}
        </button>
      </div>
    </footer>
  </dialog>
</template>

<style scoped>
.batch-create-drawer[open] {
  display: flex;
  flex-direction: column;
  width: min(560px, 100vw);
}

.drawer-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex: none;
}

.drawer-header h2 {
  margin: 0;
  font-size: 18px;
}

.drawer-header p {
  margin: 4px 0 0;
  color: var(--ink-soft);
  font-size: 13px;
}

.drawer-close {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink-soft);
  cursor: pointer;
}

.drawer-close:hover:not(:disabled) {
  background: var(--surface-soft);
  color: var(--ink);
}

.drawer-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 16px;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 16px 22px 20px;
}

/* 顶部摘要卡片 */
.summary-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}

.summary-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 11px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface-soft);
  min-width: 0;
}

.summary-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 600;
}

.summary-value {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}

.summary-value.muted {
  color: var(--ink-soft);
  font-weight: 600;
}

.summary-value.status-ready {
  color: #17684f;
}

.summary-value.status-warn {
  color: #89500a;
}

.summary-sub {
  color: var(--ink-soft);
  font-size: 11px;
  line-height: 1.35;
}

.inline-link {
  display: inline-flex;
  align-items: center;
  align-self: flex-start;
  min-height: 20px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--primary);
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
  cursor: pointer;
}

.inline-link:hover:not(:disabled) {
  text-decoration: underline;
}

/* 通用分组 */
.section-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
  border: 0;
  padding: 0;
  margin: 0;
  min-width: 0;
}

.section-title {
  padding: 0;
  margin: 0;
  font-size: 13px;
  font-weight: 700;
  color: var(--ink);
}

/* 生成范围两段切换 */
.scope-switch {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.scope-option {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  text-align: left;
  cursor: pointer;
  transition: border-color .15s ease, background-color .15s ease;
}

.scope-option strong {
  font-size: 13px;
  color: var(--ink);
}

.scope-option small {
  font-size: 11px;
  color: var(--ink-soft);
  line-height: 1.35;
}

.scope-option:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: var(--surface-soft);
}

.scope-option[aria-pressed="true"] {
  border-color: var(--primary);
  background: var(--primary-soft);
  box-shadow: inset 0 0 0 1px rgba(7, 91, 245, 0.14);
}

.scope-option[aria-pressed="true"] strong {
  color: #1747a7;
}

/* 选镜面板 */
.shot-picker {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface-soft);
}

.range-bar {
  display: flex;
  gap: 6px;
  align-items: center;
}

.range-input {
  flex: 1;
  min-width: 0;
  min-height: 34px;
  padding: 5px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  font-size: 12px;
}

.range-feedback {
  margin: 0;
  font-size: 12px;
  line-height: 1.4;
}

.range-feedback.info {
  color: #17684f;
}

.range-feedback.error {
  color: #a42335;
}

.picker-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
}

.picker-count {
  font-size: 12px;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
}

.picker-count strong {
  color: var(--ink);
}

.picker-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.picker-btn {
  min-height: 28px;
  padding: 3px 9px;
  border: 1px solid var(--line-strong);
  border-radius: 7px;
  background: var(--surface);
  color: var(--ink);
  font-size: 12px;
  cursor: pointer;
}

.picker-btn:hover:not(:disabled) {
  background: #edf3fc;
  border-color: #b4c8ea;
}

.picker-btn[aria-pressed="true"] {
  background: var(--primary-soft);
  border-color: #bdd1ff;
  color: #1747a7;
  font-weight: 600;
}

.picker-btn:disabled {
  opacity: .5;
  cursor: default;
}

.picker-empty {
  margin: 4px 0;
  padding: 12px;
  text-align: center;
  color: var(--ink-soft);
  font-size: 12px;
}

.shot-options {
  display: flex;
  flex-direction: column;
  max-height: 240px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
}

.shot-option-row {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 8px 10px;
  border-top: 1px solid var(--line);
  cursor: pointer;
  transition: background-color .12s ease;
}

.shot-option-row:first-child {
  border-top: 0;
}

.shot-option-row:hover {
  background: var(--surface-soft);
}

.shot-option-row.checked {
  background: #f4f8ff;
}

.shot-option-row input[type="checkbox"] {
  margin-top: 2px;
  flex: none;
  accent-color: var(--primary);
}

.shot-option-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}

.shot-option-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.shot-option-head strong {
  font-size: 13px;
  color: var(--ink);
}

.shot-dur {
  margin-left: auto;
  font-size: 11px;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
}

.shot-option-desc {
  font-size: 12px;
  color: var(--ink-soft);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 可勾选选项卡片（音频 / 制作关联） */
.option-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 13px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
  cursor: pointer;
  transition: border-color .15s ease, background-color .15s ease;
}

.option-card:hover:not(.disabled) {
  border-color: var(--line-strong);
  background: var(--surface-soft);
}

.option-card.active {
  border-color: #bdd1ff;
  background: var(--primary-soft);
}

.option-card.disabled {
  background: var(--surface-soft);
  opacity: .72;
  cursor: default;
}

.option-card input[type="checkbox"] {
  margin-top: 3px;
  flex: none;
  accent-color: var(--primary);
}

.option-card-body {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1;
}

.option-card-head {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  color: var(--ink);
  font-size: 13px;
}

.option-card-body small {
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.45;
}

/* 只读状态卡片（降噪中性风） */
.status-card {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 13px;
  color: var(--ink-soft);
}

.status-card > svg {
  flex: none;
  margin-top: 2px;
}

.status-card strong {
  display: block;
  color: var(--ink);
  font-size: 13px;
  margin-bottom: 2px;
}

.status-card p {
  margin: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.status-card code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink);
  font-size: 12px;
}

.status-card-content {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.muted-card {
  background: var(--surface-soft);
}

.warn-card {
  background: #fff8eb;
  border-color: #f3d7a4;
  color: #89500a;
}

/* 小标签 */
.mini-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 5px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 600;
}

.mini-tag.accent {
  background: var(--primary-soft);
  border-color: #bdd1ff;
  color: #1747a7;
}

.rule-card {
  font-size: 12px;
}

.rule-card strong {
  font-size: 12px;
}

/* 预检告警 */
.alert-banner {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.5;
}

.alert-banner > svg {
  flex: none;
  margin-top: 2px;
}

.alert-banner.warn {
  background: #fff8eb;
  border: 1px solid #f3d7a4;
  color: #89500a;
}

.alert-banner.error {
  background: #fff0f2;
  border: 1px solid #f5c2c9;
  color: #a42335;
}

.alert-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}

.alert-body p {
  margin: 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

/* 底部操作栏 */
.drawer-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex: none;
  padding: 14px 22px;
  border-top: 1px solid var(--line);
  background: var(--surface);
}

.footer-summary {
  font-size: 12px;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
  min-width: 0;
  overflow-wrap: anywhere;
}

.footer-summary.empty {
  color: #89500a;
}

.footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.footer-actions button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 36px;
  padding: 6px 14px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink);
  font-size: 13px;
  cursor: pointer;
}

.footer-actions button:hover:not(:disabled) {
  background: var(--surface-soft);
  border-color: var(--line-strong);
}

.footer-actions button:disabled {
  opacity: .52;
  cursor: default;
}

.footer-actions .btn-primary {
  background: var(--primary);
  border-color: var(--primary);
  color: #fff;
  font-weight: 650;
}

.footer-actions .btn-primary:hover:not(:disabled) {
  background: var(--primary-hover);
  border-color: var(--primary-hover);
  color: #fff;
}

.spin {
  animation: spin 1s linear infinite;
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

@media (max-width: 520px) {
  .summary-grid,
  .scope-switch {
    grid-template-columns: minmax(0, 1fr);
  }

  .drawer-footer {
    flex-direction: column;
    align-items: stretch;
  }

  .footer-actions {
    justify-content: flex-end;
  }
}
</style>
