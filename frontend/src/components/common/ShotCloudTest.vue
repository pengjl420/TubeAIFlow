<script setup lang="ts">
import { Clapperboard as ClapperboardIcon, Cloud, Image, Maximize2, Play, Video, X } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  createShotImageJob, createShotVideoJob, getDefaultShotConnection, listShotImageJobs,
  shotImageUrl, shotVideoUrl, updateShotImageJob, type Reference, type ShotImageConnection, type ShotImageJob,
} from '../../api/shotBooks'

const props = defineProps<{
  bookId: string; shotId: string; disabled: boolean; references?: Reference[]; asset?: boolean; visible?: boolean
}>()
const emit = defineEmits<{ 'references-changed': [] }>()
const skipped = ref<string[]>([])
const missing = computed(() => (props.references || []).filter(item => item.required && item.image_status === 'missing'))
const used = computed(() => (props.references || []).filter(item =>
  item.required || (item.image_status !== 'missing' && !skipped.value.includes(item.asset_id))))
const savedConnection = ref<ShotImageConnection | null>(null)
const configLoading = ref(false)
const configError = ref('')
const usesTextReferences = computed(() => !!savedConnection.value?.image_workflow_path &&
  used.value.length > (savedConnection.value.image_dynamic_reference_capacity || savedConnection.value.image_reference_nodes?.length || 0))
const imageBlock = computed(() => !savedConnection.value?.image_workflow_path)
const videoConfigured = computed(() => !!savedConnection.value?.video_configured)
const jobs = ref<ShotImageJob[]>([])
const error = ref('')
const refreshError = ref('')
const busy = ref(false)
const ready = ref(false)
const labels: Record<string, string> = {
  waiting_references: '正在准备参考图', pending: '本地排队', submitting: '正在提交',
  remote: '等待云端结果', downloading: '正在归档',
  succeeded: '已归档', failed: '失败', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束', batch_skipped: '批量已停止',
}
const active = computed(() => jobs.value.some(job => !['succeeded', 'failed', 'closed', 'batch_skipped'].includes(job.status)))
const currentImage = computed(() => jobs.value.find(job => job.status === 'succeeded' && job.images.length))
const currentVideo = computed(() => jobs.value.find(job => job.status === 'succeeded' && job.videos.length))
const previewDialog = ref<HTMLDialogElement | null>(null)
const preview = ref<{ kind: 'image' | 'video'; url: string } | null>(null)
const canSubmit = computed(() => !busy.value && !props.disabled && !active.value && ready.value &&
  !refreshError.value && !configLoading.value && !configError.value && !!savedConnection.value)
const requestIds: Partial<Record<'sequence' | 'image' | 'video', string>> = {}
let timer: number | undefined
let disposed = false
let refreshSequence = 0
let referenceVersion: string | undefined
let connectionRequest = 0

async function refreshConfig() {
  const request = ++connectionRequest
  configLoading.value = true
  configError.value = ''
  try {
    const connection = await getDefaultShotConnection()
    if (!disposed && request === connectionRequest) savedConnection.value = connection
  } catch (reason) {
    if (!disposed && request === connectionRequest) configError.value = (reason as Error).message
  } finally {
    if (request === connectionRequest) configLoading.value = false
  }
}

watch(() => props.visible, visible => { if (visible) void refreshConfig() })

async function refreshJobs() {
  const current = ++refreshSequence
  try {
    const result = await listShotImageJobs(props.bookId, props.shotId, !!props.asset)
    if (disposed || current !== refreshSequence) return
    jobs.value = result
    const version = JSON.stringify(result.filter(job => job.media_kind === 'image').map(job =>
      [job.id, job.references.map(item => item.sha256),
      props.asset && job.status === 'succeeded']))
    if (version !== referenceVersion) {
      referenceVersion = version
      emit('references-changed')
    }
    ready.value = true
    refreshError.value = ''
  } catch (reason) {
    if (!disposed && current === refreshSequence) refreshError.value = (reason as Error).message
  }
}

async function poll() {
  await refreshJobs()
  if (!disposed) timer = window.setTimeout(() => void poll(), 3000)
}

onMounted(() => {
  void poll()
  if (!props.asset) void refreshConfig()
})

onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(timer)
})

function submitImageForm(event: SubmitEvent) {
  void submit((event.submitter as HTMLButtonElement | null)?.value === 'sequence' ? 'sequence' : 'image')
}

function openPreview(kind: 'image' | 'video', url: string) {
  preview.value = { kind, url }
  previewDialog.value?.showModal()
}

async function submit(mode: 'sequence' | 'image' | 'video') {
  if (!canSubmit.value || (mode !== 'video' && (used.value.length > 5 || imageBlock.value)) ||
    (mode !== 'image' && !videoConfigured.value) || (mode === 'video' && !currentImage.value)) return
  busy.value = true
  error.value = ''
  try {
    const input = {
      request_id: requestIds[mode] ||= crypto.randomUUID(),
      skip_optional_assets: skipped.value,
      generate_video: mode === 'sequence',
    }
    if (mode === 'video') {
      await createShotVideoJob(props.bookId, props.shotId, { request_id: input.request_id })
    } else {
      await createShotImageJob(props.bookId, props.shotId, input, !!props.asset)
    }
    delete requestIds[mode]
    ready.value = false
    await refreshJobs()
  } catch (reason) {
    error.value = (reason as Error).message
    emit('references-changed')
  } finally {
    busy.value = false
  }
}

async function update(job: ShotImageJob, action: 'resume' | 'resolve-unknown') {
  if (busy.value) return
  if (action === 'resolve-unknown' &&
    !window.confirm('请先确认云端队列中此任务已结束或未接收。人工结束只更新本地状态。')) return
  busy.value = true
  error.value = ''
  try {
    await updateShotImageJob(props.bookId, props.shotId, job.id, action, !!props.asset)
    ready.value = false
    await refreshJobs()
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section class="cloud" :class="{ 'cloud-standalone': asset }">
    <h3><Cloud :size="17" /> {{ asset ? '参考图生成记录' : '生成与预览' }}</h3>
    <form v-if="!asset" @submit.prevent="submitImageForm">
      <div class="actions">
        <button type="submit" value="image" class="shot-primary" :disabled="!canSubmit || !!imageBlock || used.length > 5">
          {{ currentImage ? '重新生成图片' : '生成图片' }}
        </button>
        <button type="submit" value="sequence" :disabled="!canSubmit || !!imageBlock || used.length > 5 || !videoConfigured">
          生成图片和视频
        </button>
        <button type="button" :disabled="!canSubmit || !currentImage || !videoConfigured" @click="submit('video')">
          {{ currentVideo ? '重新生成视频' : '生成视频' }}
        </button>
      </div>
      <p v-if="missing.length" role="status">先用所选图片工作流生成参考图，归档后再用同一工作流生成镜头图片：{{ missing.map(item => item.display_name + ' · ' + item.variant_key).join('、') }}</p>
      <p v-if="usesTextReferences && used.length <= 5" class="generation-status">
        未绑定图片输入节点的参考资产，将通过文字描述加入镜头提示词。
      </p>
      <template v-if="references?.length">
        <label v-for="item in references.filter(item => !item.required && item.image_status !== 'missing')" :key="item.asset_id" class="optional-ref">
          <input v-model="skipped" type="checkbox" :value="item.asset_id"> 跳过可选参考图 {{ item.display_name }} · {{ item.variant_key }}
        </label>
        <ol v-if="used.length">
          <li v-for="item in used" :key="item.asset_id">
            {{ item.display_name }} · {{ item.variant_key }}
          </li>
        </ol>
        <p v-if="used.length > 5" role="alert">最多使用 5 张参考图。请跳过本次不需要的可选参考图。</p>
      </template>
      <p v-if="disabled" class="generation-status">请先保存镜头修改，或等待当前操作完成。</p>
      <p v-else-if="active" class="generation-status">有任务尚未结束，请查看下方记录。</p>
      <p v-else-if="configLoading" role="status">正在读取云端生成配置…</p>
      <p v-else-if="configError" role="alert">{{ configError }} <button type="button" @click="refreshConfig">重试</button></p>
      <p v-else-if="!savedConnection || imageBlock || !videoConfigured" class="generation-status">
        {{ !savedConnection ? '请选择默认连接。' : imageBlock ? '生成图片前请保存图片工作流。' : '生成视频前请保存图生视频工作流。' }}
        <RouterLink to="/settings/cloud-gpu#comfyui">前往 ComfyUI 生成配置</RouterLink>
      </p>
    </form>

    <p v-if="error || refreshError" role="alert">{{ error || refreshError }}</p>
    <p v-if="asset && ready && !jobs.length">暂无生成记录。</p>
    <details v-if="jobs.length" class="cloud-disclosure history" :open="asset || active || jobs[0]?.status === 'failed'">
      <summary>任务记录（{{ jobs.length }}）<span v-if="!asset"> · {{ labels[jobs[0]?.status] || jobs[0]?.status }}</span></summary>
      <article v-for="job in jobs" :key="job.id" class="job">
        <strong>{{ job.media_kind === 'video' ? '视频' : '图片' }} · {{ labels[job.status] || job.status }}</strong>
        <small v-if="job.elapsed_ms != null"> · {{ (job.elapsed_ms / 1000).toFixed(1) }} 秒</small>
        <small v-if="job.prompt_id">云端 ID {{ job.prompt_id }}</small>
        <p v-if="job.error">{{ job.error }}</p>
        <details v-if="job.references.length">
          <summary>本次关联 {{ job.references.length }} 张参考图</summary>
          <ol><li v-for="item in job.references" :key="item.asset_id">
            {{ item.display_name }} · {{ item.variant_key }} ·
            <code v-if="item.sha256" :title="item.sha256">{{ item.sha256.slice(0, 12) }}</code>
            <span v-else>待归档</span>
            <span v-if="item.usage_note"> · {{ item.usage_note }}</span>
          </li></ol>
        </details>
        <button v-if="['waiting_remote', 'waiting_download'].includes(job.status)"
          :disabled="busy" @click="update(job, 'resume')">{{ job.status === 'waiting_remote' ? '恢复查询' : '恢复下载' }}</button>
        <button v-if="['submission_unknown', 'waiting_remote'].includes(job.status)"
          :disabled="busy" @click="update(job, 'resolve-unknown')">核对后结束本地任务</button>
        <div v-if="asset && job.images.length" class="previews">
          <div v-for="image in job.images" :key="image.filename">
            <a :href="shotImageUrl(bookId, shotId, job.id, image.filename, !!asset)" target="_blank" rel="noopener">
              <img :src="shotImageUrl(bookId, shotId, job.id, image.filename, !!asset)" alt="生成图片" loading="lazy">
              <small>{{ image.width }} × {{ image.height }}</small>
            </a>
          </div>
        </div>
      </article>
    </details>
    <div v-if="!asset" class="media-results">
      <div v-if="!currentImage && !currentVideo" class="media-empty">
        <ClapperboardIcon :size="29" />
        {{ !ready && !refreshError ? '正在读取生成结果…' : active ? '生成任务已排队，请查看任务记录' : '暂无归档图片或视频' }}
      </div>
      <div v-if="currentImage" class="media-card">
        <strong class="media-label"><Image :size="16" /> 当前图片</strong>
        <div class="previews">
          <div v-for="image in currentImage.images" :key="image.filename">
            <button type="button" class="media-thumbnail" aria-label="放大预览图片" title="放大预览图片"
              @click="openPreview('image', shotImageUrl(bookId, shotId, currentImage.id, image.filename, false))">
              <img :src="shotImageUrl(bookId, shotId, currentImage.id, image.filename, false)" alt="" loading="lazy">
              <Maximize2 class="preview-icon" :size="16" aria-hidden="true" />
            </button>
            <small>{{ image.width }} × {{ image.height }}</small>
          </div>
        </div>
      </div>
      <div v-if="currentVideo" class="media-card">
        <strong class="media-label"><Video :size="16" /> 当前视频</strong>
        <div class="previews">
          <div v-for="video in currentVideo.videos" :key="currentVideo.id + video.filename">
            <button type="button" class="media-thumbnail" aria-label="放大并播放视频" title="放大并播放视频"
              @click="openPreview('video', shotVideoUrl(bookId, shotId, currentVideo.id, video.filename))">
              <video :src="shotVideoUrl(bookId, shotId, currentVideo.id, video.filename) + '#t=0.001'"
                muted playsinline preload="metadata" aria-hidden="true"></video>
              <Play class="preview-icon" :size="16" aria-hidden="true" />
            </button>
            <small><a :href="shotVideoUrl(bookId, shotId, currentVideo.id, video.filename)" download>下载 MP4</a> · {{ video.width }} × {{ video.height }} · {{ (video.duration_ms / 1000).toFixed(1) }} 秒</small>
          </div>
        </div>
      </div>
      <p v-if="currentVideo && currentVideo.source_image_job_id !== currentImage?.id" class="media-note">此视频使用上一版图片。重新生成视频将使用当前图片。</p>
      <dialog ref="previewDialog" class="media-dialog" :aria-label="preview?.kind === 'video' ? '视频预览' : '图片预览'" @close="preview = null">
        <div class="preview-heading">
          <strong>{{ preview?.kind === 'video' ? '视频预览' : '图片预览' }}</strong>
          <button type="button" autofocus aria-label="关闭预览" @click="previewDialog?.close()"><X :size="18" /></button>
        </div>
        <video v-if="preview?.kind === 'video'" :src="preview.url" autoplay controls playsinline></video>
        <img v-else-if="preview" :src="preview.url" alt="当前镜头图片">
      </dialog>
    </div>
  </section>
</template>

<style scoped>
.cloud { min-width: 0; padding: 13px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 10px; }
.cloud-standalone { margin-top: 14px; }
.cloud h3, .media-label { display: flex; gap: 7px; align-items: center; }
.cloud h3 { margin: 0 0 12px; font-size: 15px; }
.cloud h3 svg, .media-label svg { color: var(--primary); }
.cloud label { display: grid; gap: 5px; margin: 10px 0; font-size: 13px; font-weight: 600; }
.cloud input, .cloud select { width: 100%; min-width: 0; padding: 8px; background: var(--surface); color: var(--ink); border: 1px solid var(--line-strong); border-radius: 7px; }
.cloud p, .job small { white-space: pre-wrap; overflow-wrap: anywhere; }
.cloud [role="alert"] { color: #a12129; }
.previews { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr)); gap: 9px; }
.history .previews { grid-template-columns: repeat(auto-fill, min(100%, var(--storyboard-preview-width))); }
.previews img, .previews video { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain; background: #131b2a; border-radius: 7px; }
.previews small { display: block; margin-top: 4px; }
.media-label { margin: 0 0 8px; }
.media-empty { display: grid; place-content: center; justify-items: center; gap: 7px; min-height: 115px; background: var(--surface); border: 1px dashed var(--line-strong); border-radius: 8px; color: var(--ink-soft); text-align: center; padding: 10px; }
.media-results { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 14px; }
.media-empty, .media-note { flex-basis: 100%; }
.media-card { width: min(100%, var(--storyboard-preview-width)); }
.cloud button.media-thumbnail { display: block; position: relative; width: 100%; padding: 0; }
.media-thumbnail video { pointer-events: none; }
.preview-icon { position: absolute; right: 7px; bottom: 7px; padding: 5px; box-sizing: content-box; color: #fff; background: #131b2ad9; border-radius: 5px; }
.media-note { margin: 0; }
.media-dialog { width: min(1100px, calc(100% - 32px)); max-height: calc(100dvh - 32px); box-sizing: border-box; padding: 12px; background: var(--surface); color: var(--ink); border: 1px solid var(--line); border-radius: 10px; }
.media-dialog::backdrop { background: rgb(19 27 42 / 72%); }
.preview-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 10px; }
.preview-heading button { display: grid; place-items: center; }
.media-dialog img, .media-dialog video { display: block; width: 100%; max-height: calc(100dvh - 110px); object-fit: contain; background: #131b2a; border-radius: 7px; }
.cloud-disclosure { margin-top: 9px; padding: 9px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
.cloud-disclosure summary { cursor: pointer; font-weight: 600; overflow-wrap: anywhere; }
.generation-status { background: var(--primary-soft); border-radius: 7px; padding: 7px 9px; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; }
.cloud button { cursor: pointer; padding: 7px 10px; border: 1px solid var(--line-strong); background: var(--surface); color: var(--ink); border-radius: 7px; }
.cloud button.shot-primary { color: #fff; border-color: var(--primary); background: var(--primary); }
.cloud button:disabled { opacity: .52; cursor: default; }
.history .job { border-top: 1px solid var(--line); margin-top: 10px; padding-top: 10px; }
.job > small { display: block; }
.job button { margin: 6px 8px 0 0; }
.cloud .optional-ref { display: flex; align-items: center; }
.optional-ref input { width: auto; }
</style>
