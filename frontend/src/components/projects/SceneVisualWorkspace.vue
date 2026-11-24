<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { CheckCircle2, CirclePause, FolderSearch, Image, Loader2, Trash2 } from 'lucide-vue-next'
import {
  clearSceneImage, enqueueSceneImageJob, getProjectJob,
  getLocalAssetCandidates, getSceneAssets, localAssetUrl, pauseProjectJob, projectOutputUrl,
  resumeProjectJob, scanProjectAssets, selectLocalAssetCandidate, selectSceneImage,
  type LocalAssetCandidate, type ProjectTask, type SceneAssets,
} from '../../api/projects'
import type { VisualScene } from '../../types/storyboard'
import { confirmAction, showToast } from '../../services/feedback'

const props = defineProps<{ projectId: string; scene: VisualScene }>()
const assets = ref<SceneAssets | null>(null)
const loading = ref(false)
const operating = ref(false)
const job = ref<ProjectTask | null>(null)
const sourceTab = ref<'generated' | 'local'>('generated')
const localCandidates = ref<LocalAssetCandidate[]>([])
const scanSummary = ref('')
let generation = 0
let disposed = false
function context() {
  const version = generation
  return { projectId: props.projectId, sceneId: props.scene.id, current: () => !disposed && version === generation }
}

function wait(milliseconds: number) {
  return new Promise(resolve => window.setTimeout(resolve, milliseconds))
}

async function waitForJob(initial: ProjectTask, ctx = context()): Promise<ProjectTask> {
  let current = initial
  if (!ctx.current()) return current
  job.value = current
  while (ctx.current() && current.id && ['queued', 'running'].includes(current.status)) {
    await wait(1000)
    if (!ctx.current()) return current
    current = await getProjectJob(ctx.projectId, current.id)
    if (ctx.current()) job.value = current
  }
  if (ctx.current() && current.status === 'failed') throw new Error(current.error_message || 'Job 执行失败')
  return current
}

async function load() {
  const ctx = context()
  loading.value = true
  try { const result = await getSceneAssets(ctx.projectId, ctx.sceneId); if (ctx.current()) assets.value = result }
  catch (reason) { if (ctx.current()) showToast({ title: '加载 Scene 素材失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) loading.value = false }
}

async function select(variantId: string) {
  const ctx = context()
  operating.value = true
  try {
    const result = await selectSceneImage(ctx.projectId, ctx.sceneId, variantId)
    if (!ctx.current()) return
    assets.value = result
      showToast({ title: '素材已分配', description: '下游工程交付产物已标记失效。', tone: 'success' })
  } catch (reason) { if (ctx.current()) showToast({ title: '分配素材失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function scanAndMatch() {
  const ctx = context()
  operating.value = true
  try {
    const scanJob = await waitForJob(await scanProjectAssets(ctx.projectId), ctx)
    if (!ctx.current()) return
    const result = scanJob.result || {}
    const candidates = await getLocalAssetCandidates(ctx.projectId, ctx.sceneId)
    if (!ctx.current()) return
    localCandidates.value = candidates
    scanSummary.value = `发现 ${Number(result.discovered || 0)}，新增索引 ${Number(result.indexed || 0)}，跳过 ${Number(result.skipped || 0)}`
  } catch (reason) { if (ctx.current()) showToast({ title: '本地素材索引失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function loadLocalCandidates() {
  const ctx = context()
  sourceTab.value = 'local'
  operating.value = true
  try { const candidates = await getLocalAssetCandidates(ctx.projectId, ctx.sceneId)
    if (!ctx.current()) return
    localCandidates.value = candidates }
  catch (reason) { if (ctx.current()) showToast({ title: '加载本地素材失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function selectLocal(candidateId: string) {
  const ctx = context()
  operating.value = true
  try {
    const result = await selectLocalAssetCandidate(ctx.projectId, ctx.sceneId, candidateId)
    if (!ctx.current()) return
    assets.value = result
      showToast({ title: '本地素材已分配', description: '该 Scene 的工程交付产物已标记失效。', tone: 'success' })
  } catch (reason) { if (ctx.current()) showToast({ title: '分配本地素材失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function clearSelection() {
  const ctx = context()
  const confirmed = await confirmAction({ title: '清除素材分配', description: 'Scene 将缺少工程交付需要的素材。', confirmText: '清除分配', tone: 'warning' })
  if (!confirmed || !ctx.current()) return
  operating.value = true
  try { const result = await clearSceneImage(ctx.projectId, ctx.sceneId); if (ctx.current()) assets.value = result }
  catch (reason) { if (ctx.current()) showToast({ title: '清除素材失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function regenerateCandidates() {
  const ctx = context()
  const confirmed = await confirmAction({ title: '重新生成图片候选', description: '现有候选和素材分配会失效，并重新运行当前 Scene 的云端图片服务。', confirmText: '重新生成', tone: 'warning' })
  if (!confirmed || !ctx.current()) return
  operating.value = true
  try {
    await waitForJob(await enqueueSceneImageJob(ctx.projectId, ctx.sceneId), ctx)
    if (!ctx.current()) return
    const updated = await getSceneAssets(ctx.projectId, ctx.sceneId)
    if (ctx.current()) assets.value = updated
    } catch (reason) { if (ctx.current()) showToast({ title: '重新生成候选失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

async function pauseJob() {
  const ctx = context()
  if (!job.value?.id) return
  try {
    const result = await pauseProjectJob(ctx.projectId, job.value.id)
    if (ctx.current()) job.value = result
  } catch (reason) { if (ctx.current()) showToast({ title: '暂停失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
}

async function resumeJob() {
  const ctx = context()
  if (!job.value?.id) return
  operating.value = true
  try {
    await waitForJob(await resumeProjectJob(ctx.projectId, job.value.id), ctx)
    if (!ctx.current()) return
    const updated = await getSceneAssets(ctx.projectId, ctx.sceneId)
    if (ctx.current()) assets.value = updated
  } catch (reason) { if (ctx.current()) showToast({ title: '恢复 Job 失败', description: reason instanceof Error ? reason.message : String(reason), tone: 'danger' }) }
  finally { if (ctx.current()) operating.value = false }
}

onBeforeUnmount(() => { disposed = true; generation++ })
watch(() => [props.projectId, props.scene.id], () => { generation++; assets.value = null; job.value = null; operating.value = false; localCandidates.value = []; scanSummary.value = ''; sourceTab.value = 'generated'; void load() })
onMounted(load)
</script>

<template>
  <section class="visual-workspace">
    <header><div><h1>Scene {{ scene.scene_index }} · 素材审阅</h1><p>{{ scene.storyboard?.visual_summary }}</p></div><div class="header-actions"><button :disabled="operating || scene.locked_visual" @click="regenerateCandidates">重新生成候选</button><button v-if="assets?.assignments.length" class="clear" :disabled="operating || scene.locked_visual" @click="clearSelection"><Trash2 :size="13" />清除分配</button></div></header>
    <div v-if="job && ['queued', 'running', 'paused'].includes(job.status)" class="job-status"><Loader2 v-if="job.status !== 'paused'" class="spin" :size="15" /><CirclePause v-else :size="15" /><span>{{ job.status === 'queued' ? 'Job 排队中' : job.status === 'paused' ? 'Job 已暂停' : `正在执行 ${job.stage}` }}</span><b>{{ Math.round(job.progress || 0) }}%</b><button v-if="job.status === 'paused'" @click="resumeJob">继续</button><button v-else @click="pauseJob">暂停</button></div>
    <div v-if="loading" class="empty"><Loader2 class="spin" :size="24" />加载素材…</div>
    <template v-else>
      <nav class="source-tabs"><button :class="{ active: sourceTab === 'generated' }" @click="sourceTab = 'generated'">AI 图片</button><button :class="{ active: sourceTab === 'local' }" @click="loadLocalCandidates">本地素材</button></nav>
      <template v-if="sourceTab === 'generated'"><div v-if="assets?.variants.length" class="candidate-grid"><article v-for="variant in assets.variants" :key="variant.id" :class="{ selected: variant.selected }"><div class="image-wrap"><img v-if="variant.status === 'completed'" :src="projectOutputUrl(projectId, variant.path)" :alt="`候选 ${variant.variant_index}`" /><div v-else><Image :size="24" />{{ variant.status }}</div><span v-if="variant.selected"><CheckCircle2 :size="14" />已选</span></div><div><strong>候选 {{ variant.variant_index }}</strong><small>{{ variant.width }}×{{ variant.height }} · Seed {{ variant.seed }}</small><details><summary>查看生成参数与提示词</summary><p>{{ variant.prompt }}</p></details><button :disabled="operating || scene.locked_visual || variant.status !== 'completed' || variant.selected" @click="select(variant.id)">{{ variant.selected ? '当前素材' : '使用此素材' }}</button></div></article></div><div v-else class="empty"><Image :size="30" /><strong>暂无图片候选</strong><span>运行视觉生成阶段后，可在这里比较并人工选择素材。</span></div></template>
      <template v-else><div class="local-toolbar"><div><strong>Scene 语义匹配</strong><small>{{ scanSummary || '按文件名、标签、画面规格与项目内重复情况排序' }}</small></div><button :disabled="operating || scene.locked_visual" @click="scanAndMatch"><FolderSearch :size="14" />扫描并匹配</button></div><div v-if="localCandidates.length" class="candidate-grid local-grid"><article v-for="candidate in localCandidates" :key="candidate.id"><div class="image-wrap"><img v-if="candidate.media_type === 'image'" :src="localAssetUrl(projectId, candidate.path)" :alt="candidate.filename" /><video v-else muted preload="metadata" :src="localAssetUrl(projectId, candidate.path)" /><span>{{ Math.round(candidate.score * 100) }}% · {{ candidate.status }}</span></div><div><strong>{{ candidate.filename }}</strong><small>{{ candidate.width || '—' }}×{{ candidate.height || '—' }}<template v-if="candidate.duration_ms"> · {{ (candidate.duration_ms / 1000).toFixed(1) }} 秒</template></small><p>{{ candidate.description }}<template v-if="candidate.conflicts.length"> · 已在本项目使用</template></p><button :disabled="operating || scene.locked_visual" @click="selectLocal(candidate.id)">使用此素材</button></div></article></div><div v-else class="empty"><FolderSearch :size="30" /><strong>暂无本地素材候选</strong><span>在项目设置中配置素材目录，然后扫描建立本地索引。</span><button :disabled="operating || scene.locked_visual" @click="scanAndMatch">扫描素材目录</button></div></template>
    </template>
  </section>
</template>

<style scoped>
.visual-workspace{min-width:0}.visual-workspace>header{align-items:flex-start;display:flex;justify-content:space-between;margin-bottom:14px}.visual-workspace h1{font-size:18px;margin:0}.visual-workspace header p{color:#7b8799;font-size:11px;margin:5px 0;max-width:650px}.visual-workspace button{align-items:center;background:#075bf5;border-radius:7px;color:#fff;display:flex;font-size:11px;font-weight:700;gap:5px;padding:8px 11px}.visual-workspace button:disabled{opacity:.5}.visual-workspace .clear{background:#fff;border:1px solid #dce3ec;color:#657187}.candidate-grid{display:grid;gap:12px;grid-template-columns:repeat(2,minmax(0,1fr))}.candidate-grid article{border:1px solid #e0e6ee;border-radius:9px;overflow:hidden}.candidate-grid article.selected{border-color:#4c91f2;box-shadow:0 0 0 2px rgba(7,91,245,.1)}.image-wrap{aspect-ratio:16/9;background:#eef1f5;position:relative}.image-wrap img{height:100%;object-fit:cover;width:100%}.image-wrap>div{align-items:center;color:#8792a4;display:flex;height:100%;justify-content:center}.image-wrap>span{align-items:center;background:#075bf5;border-radius:12px;color:#fff;display:flex;font-size:10px;gap:3px;padding:4px 7px;position:absolute;right:7px;top:7px}.candidate-grid article>div:last-child{padding:10px}.candidate-grid strong,.candidate-grid small{display:block}.candidate-grid small{color:#8792a4;font-size:9px;margin-top:3px}.candidate-grid details[open] p{display:block;white-space:pre-wrap;overflow-wrap:anywhere}.candidate-grid summary{cursor:pointer;font-size:12px;margin:8px 0}.candidate-grid p{color:#5d697d;display:-webkit-box;font-size:10px;line-height:1.5;overflow:hidden;-webkit-box-orient:vertical;-webkit-line-clamp:3}.empty{align-items:center;color:#8490a3;display:flex;flex-direction:column;gap:8px;justify-content:center;min-height:180px;text-align:center}.empty strong{color:#536078}.empty span{font-size:11px}.visual-workspace video{background:#111;border-radius:9px;max-height:480px;width:100%}.spin{animation:spin .8s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}@media(max-width:720px){.candidate-grid{grid-template-columns:1fr}}
</style>

<style scoped>
.header-actions{display:flex;gap:7px}
.source-tabs{display:flex;gap:5px;margin-bottom:12px}.source-tabs button{background:#eef2f7;color:#617087}.source-tabs button.active{background:#075bf5;color:#fff}.local-toolbar{align-items:center;background:#f5f8fc;border-radius:8px;display:flex;justify-content:space-between;margin-bottom:12px;padding:9px 11px}.local-toolbar>div{display:grid}.local-toolbar strong{font-size:11px}.local-toolbar small{color:#8490a3;font-size:9px;margin-top:2px}.local-grid video{height:100%;object-fit:cover;width:100%}
.job-status{align-items:center;background:#172033;border-radius:8px;color:#fff;display:flex;font-size:11px;gap:8px;margin-bottom:12px;padding:9px 11px}.job-status span{flex:1}.job-status b{font-size:10px}.job-status button{background:#fff;color:#26354d;padding:5px 8px}
</style>
