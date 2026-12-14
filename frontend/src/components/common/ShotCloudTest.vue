<script setup lang="ts">
import { Clapperboard as ClapperboardIcon, ChevronDown, Cloud, Image, Maximize2, Play, Video, X } from 'lucide-vue-next'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  createShotImageJob, createShotVideoJob, getDefaultShotConnection, listShotImageJobs,
  shotImageUrl, shotVideoUrl, updateShotImageJob, type Reference, type ShotImageConnection, type ShotImageJob,
} from '../../api/shotBooks'
import { usePolling } from '../../composables/usePolling'
import { confirmAction } from '../../services/feedback'

const props = defineProps<{
  bookId: string; shotId: string; disabled: boolean; references?: Reference[]; asset?: boolean; visible?: boolean
  referenceGeneratable?: boolean; hasReferenceImage?: boolean; reuseShotId?: string
}>()
const emit = defineEmits<{ 'references-changed': []; 'open-reference': [id: string]; 'use-generated-reference': [jobId: string, filename: string] }>()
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
const sourceJobs = ref<ShotImageJob[]>([])
const error = ref('')
const refreshError = ref('')
const busy = ref(false)
const ready = ref(false)
const labels: Record<string, string> = {
  waiting_references: '正在准备参考图', queued: '批次排队中', pending: '本地排队', submitting: '正在提交',
  remote: '等待云端结果', downloading: '正在归档',
  succeeded: '已归档', failed: '失败', waiting_remote: '等待恢复查询', waiting_download: '等待恢复下载',
  submission_unknown: '提交状态未知', closed: '已人工结束', batch_skipped: '批量已停止',
}
const isReuseShot = computed(() => !props.asset && !!props.reuseShotId)
const imageShotId = computed(() => props.reuseShotId || props.shotId)
const active = computed(() => jobs.value.some(job => !['succeeded', 'failed', 'closed', 'batch_skipped'].includes(job.status)))
const currentImage = computed(() => (isReuseShot.value ? sourceJobs.value : jobs.value).find(job => job.status === 'succeeded' && job.images.length))
const currentVideo = computed(() => jobs.value.find(job => job.status === 'succeeded' && job.videos.length))
const mediaKind = ref<'image' | 'video'>()
const currentKind = computed(() => mediaKind.value ?? (currentVideo.value && !currentImage.value ? 'video' : 'image'))
const imageOutput = ref(0)
const videoOutput = ref(0)
const previewImage = computed(() => currentImage.value?.images[imageOutput.value])
const previewVideo = computed(() => currentVideo.value?.videos[videoOutput.value])
watch(() => currentImage.value?.id, () => { imageOutput.value = 0 })
watch(() => currentVideo.value?.id, () => { videoOutput.value = 0 })
const previewDialog = ref<HTMLDialogElement | null>(null)
const preview = ref<{ kind: 'image' | 'video'; url: string } | null>(null)
const canSubmit = computed(() => !busy.value && !props.disabled && !active.value && ready.value &&
  !refreshError.value && !configLoading.value && !configError.value && !!savedConnection.value)
const requestIds: Partial<Record<'sequence' | 'image' | 'video', string>> = {}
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
    const [result, reused] = await Promise.all([
      listShotImageJobs(props.bookId, props.shotId, !!props.asset),
      isReuseShot.value && props.reuseShotId ? listShotImageJobs(props.bookId, props.reuseShotId, false) : Promise.resolve([]),
    ])
    if (disposed || current !== refreshSequence) return
    jobs.value = result
    sourceJobs.value = reused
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

usePolling(refreshJobs, 3000)

onMounted(() => {
  if (!props.asset || props.referenceGeneratable) void refreshConfig()
})

onBeforeUnmount(() => {
  disposed = true
})

function submitImageForm(event: SubmitEvent) {
  void submit((event.submitter as HTMLButtonElement | null)?.value === 'sequence' ? 'sequence' : 'image')
}

function openPreview(kind: 'image' | 'video', url: string) {
  preview.value = { kind, url }
  previewDialog.value?.showModal()
}

async function submit(mode: 'sequence' | 'image' | 'video') {
  if ((props.asset && (!props.referenceGeneratable || mode !== 'image')) || (isReuseShot.value && mode !== 'video') || !canSubmit.value || (mode !== 'video' && (used.value.length > 5 || imageBlock.value)) ||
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
  if (action === 'resolve-unknown') {
    const confirmed = await confirmAction({
      title: '确认人工结束任务',
      description: '请先确认云端队列中此任务已结束或未接收。人工结束只更新本地状态。',
      confirmText: '确认结束',
      tone: 'warning',
    })
    if (!confirmed) return
  }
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
    <h3 v-if="!asset"><Cloud :size="17" /> 生成与预览
      <span v-if="(currentKind === 'image' ? currentImage : currentVideo)" class="archive-status">已归档</span>
    </h3>
    <div v-if="!asset" class="media-results">
      <div class="media-switch" role="group" aria-label="预览类型">
        <button type="button" :aria-pressed="currentKind === 'image'" @click="mediaKind = 'image'"><Image :size="15" /> 当前图片</button>
        <button type="button" :aria-pressed="currentKind === 'video'" @click="mediaKind = 'video'"><Video :size="15" /> 当前视频</button>
      </div>
      <div v-if="currentKind === 'image' ? !currentImage : !currentVideo" class="media-empty">
        <ClapperboardIcon :size="29" />
        {{ !ready && !refreshError ? '正在读取生成结果…' : active ? '生成任务处理中，请查看任务记录' : currentKind === 'image' ? (isReuseShot ? `请先生成复用镜头 ${reuseShotId} 的图片` : '暂无归档图片') : '暂无归档视频' }}
      </div>
      <div v-if="currentKind === 'image' && currentImage && previewImage" class="media-card">
        <button type="button" class="media-thumbnail" aria-label="放大预览图片" title="放大预览图片"
          @click="openPreview('image', shotImageUrl(bookId, imageShotId, currentImage.id, previewImage.filename, false))">
          <img :src="shotImageUrl(bookId, imageShotId, currentImage.id, previewImage.filename, false)" alt="" loading="lazy">
          <Maximize2 class="preview-icon" :size="16" aria-hidden="true" />
        </button>
        <div class="media-caption">
          <small><template v-if="isReuseShot">复用自 {{ reuseShotId }} · </template>{{ previewImage.width }} × {{ previewImage.height }}</small>
          <select v-if="currentImage.images.length > 1" v-model.number="imageOutput" aria-label="切换归档图片">
            <option v-for="(image, index) in currentImage.images" :key="image.filename" :value="index">图片 {{ index + 1 }}</option>
          </select>
        </div>
      </div>
      <div v-if="currentKind === 'video' && currentVideo && previewVideo" class="media-card">
        <button type="button" class="media-thumbnail" aria-label="放大并播放视频" title="放大并播放视频"
          @click="openPreview('video', shotVideoUrl(bookId, shotId, currentVideo.id, previewVideo.filename))">
          <video :src="shotVideoUrl(bookId, shotId, currentVideo.id, previewVideo.filename) + '#t=0.001'"
            muted playsinline preload="metadata" aria-hidden="true"></video>
          <Play class="preview-icon" :size="16" aria-hidden="true" />
        </button>
        <div class="media-caption">
          <small><a :href="shotVideoUrl(bookId, shotId, currentVideo.id, previewVideo.filename)" download>下载 MP4</a> · {{ previewVideo.width }} × {{ previewVideo.height }} · {{ (previewVideo.duration_ms / 1000).toFixed(1) }} 秒</small>
          <select v-if="currentVideo.videos.length > 1" v-model.number="videoOutput" aria-label="切换归档视频">
            <option v-for="(video, index) in currentVideo.videos" :key="video.filename" :value="index">视频 {{ index + 1 }}</option>
          </select>
        </div>
      </div>
      <p v-if="currentKind === 'video' && currentVideo && currentVideo.source_image_job_id !== currentImage?.id" class="media-note">此视频使用上一版图片。重新生成视频将使用当前图片。</p>
      <dialog ref="previewDialog" class="media-dialog" :aria-label="preview?.kind === 'video' ? '视频预览' : '图片预览'" @close="preview = null">
        <div class="preview-heading">
          <strong>{{ preview?.kind === 'video' ? '视频预览' : '图片预览' }}</strong>
          <button type="button" autofocus aria-label="关闭预览" @click="previewDialog?.close()"><X :size="18" /></button>
        </div>
        <video v-if="preview?.kind === 'video'" :src="preview.url" autoplay controls playsinline></video>
        <img v-else-if="preview" :src="preview.url" alt="当前镜头图片">
      </dialog>
    </div>
    <template v-if="asset && referenceGeneratable">
      <button type="button" :disabled="!canSubmit || imageBlock" @click="submit('image')">
        {{ hasReferenceImage ? '重新生成参考图' : '生成参考图' }}
      </button>
      <p v-if="configLoading" role="status">正在读取云端生成配置…</p>
      <p v-else-if="configError" role="alert">{{ configError }} <button type="button" @click="refreshConfig">重试</button></p>
      <p v-else-if="imageBlock"><RouterLink to="/settings/cloud-gpu#comfyui">配置 ComfyUI 图片工作流</RouterLink></p>
    </template>
    <form v-if="!asset" @submit.prevent="submitImageForm">
      <div class="actions">
        <template v-if="isReuseShot">
          <button type="button" class="shot-primary" :disabled="!canSubmit || !currentImage || !videoConfigured" @click="submit('video')">
            {{ currentVideo ? '重新生成视频' : '生成视频' }}
          </button>
        </template>
        <template v-else>
          <button type="submit" value="image" class="shot-primary" :disabled="!canSubmit || !!imageBlock || used.length > 5">
            {{ currentImage ? '重新生成图片' : '生成图片' }}
          </button>
          <details class="generation-options">
            <summary>其他生成方式 <ChevronDown :size="14" /></summary>
            <div class="generation-menu">
              <button type="submit" value="sequence" :disabled="!canSubmit || !!imageBlock || used.length > 5 || !videoConfigured">
                生成图片和视频
              </button>
              <button type="button" :disabled="!canSubmit || !currentImage || !videoConfigured" @click="submit('video')">
                {{ currentVideo ? '重新生成视频' : '生成视频' }}
              </button>
            </div>
          </details>
        </template>
      </div>
      <p v-if="isReuseShot && !currentImage && ready" class="generation-status">
        此镜头复用 {{ reuseShotId }} 的成品图片，请先完成 {{ reuseShotId }} 的图片生成后再生成视频。
      </p>
      <p v-if="missing.length" role="status">先用所选图片工作流生成参考图，归档后再用同一工作流生成镜头图片：{{ missing.map(item => item.display_name + ' · ' + item.variant_key).join('、') }}</p>
      <p v-if="usesTextReferences && used.length <= 5" class="generation-status">
        未绑定图片输入节点的参考资产，将通过文字描述加入镜头提示词。
      </p>
      <div v-if="references?.length" class="generation-references">
        <strong>参考资产</strong>
        <label v-for="item in references.filter(item => !item.required && item.image_status !== 'missing')" :key="item.asset_id" class="optional-ref">
          <input v-model="skipped" type="checkbox" :value="item.asset_id"> 跳过可选参考图 {{ item.display_name }} · {{ item.variant_key }}
        </label>
        <ul v-if="used.length" class="reference-links">
          <li v-for="item in used" :key="item.asset_id">
            <button type="button" class="text-button" @click="emit('open-reference', item.asset_id)">{{ item.display_name }} · {{ item.variant_key }}</button>
            <small>{{ item.image_status === 'missing' ? '缺少参考图' : '已就绪' }}</small>
          </li>
        </ul>
        <p v-if="used.length > 5" role="alert">最多使用 5 张参考图。请跳过本次不需要的可选参考图。</p>
      </div>
      <p v-if="disabled" class="generation-status">请先保存镜头修改，或等待当前操作完成。</p>
      <p v-else-if="active" class="generation-status">有任务尚未结束，请查看下方记录。</p>
      <p v-else-if="configLoading" role="status">正在读取云端生成配置…</p>
      <p v-else-if="configError" role="alert">{{ configError }} <button type="button" @click="refreshConfig">重试</button></p>
      <p v-else-if="!savedConnection || (!isReuseShot && imageBlock) || !videoConfigured" class="generation-status">
        {{ !savedConnection ? '请选择默认连接。' : (!isReuseShot && imageBlock) ? '生成图片前请保存图片工作流。' : '生成视频前请保存图生视频工作流。' }}
        <RouterLink to="/settings/cloud-gpu#comfyui">前往 ComfyUI 生成配置</RouterLink>
      </p>
    </form>

    <p v-if="error || refreshError" role="alert">{{ error || refreshError }}</p>
    <p v-if="asset && ready && !jobs.length">暂无生成记录。</p>
    <details v-if="jobs.length" class="cloud-disclosure history" :open="active || jobs[0]?.status === 'failed'">
      <summary>{{ asset ? '生成记录' : '任务记录' }}（{{ jobs.length }}）<span> · {{ labels[jobs[0]?.status] || jobs[0]?.status }}</span></summary>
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
            <button v-if="job.status === 'succeeded'" type="button" :disabled="busy || disabled"
              @click="emit('use-generated-reference', job.id, image.filename)">设为当前参考图</button>
          </div>
        </div>
      </article>
    </details>

  </section>
</template>

<style scoped>
.cloud { min-width: 0; }
.cloud-standalone { margin-top: 14px; border-top: 1px solid var(--line); padding-top: 14px; }
.cloud h3, .media-switch, .media-switch button { display: flex; gap: 7px; align-items: center; }
.cloud h3 { margin: 0 0 12px; font-size: 15px; }
.cloud h3 svg, .media-switch svg { color: var(--primary); }
.cloud label { display: grid; gap: 5px; margin: 10px 0; font-size: 13px; font-weight: 600; }
.cloud input, .cloud select { width: 100%; min-width: 0; padding: 8px; background: var(--surface); color: var(--ink); border: 1px solid var(--line-strong); border-radius: 7px; }
.cloud p, .job small { white-space: pre-wrap; overflow-wrap: anywhere; }
.cloud [role="alert"] { color: #a12129; }
.previews { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr)); gap: 9px; }
.history .previews { grid-template-columns: repeat(auto-fill, min(100%, var(--storyboard-preview-width))); }
.previews img, .media-thumbnail img, .media-thumbnail video { display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain; background: #131b2a; border-radius: 7px; }
.previews small { display: block; margin-top: 4px; }

.media-empty { display: grid; place-content: center; justify-items: center; gap: 7px; min-height: 115px; background: var(--surface); border: 1px dashed var(--line-strong); border-radius: 8px; color: var(--ink-soft); text-align: center; padding: 10px; }
.media-results { display: grid; gap: 12px; margin-bottom: 14px; }
.media-card, .media-empty { width: min(100%, 360px); }
.media-empty { aspect-ratio: 16 / 9; }
.media-caption { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px; margin-top: 5px; }
.media-caption select { width: auto; padding: 4px 8px; }
.cloud button[aria-pressed=true] { color: var(--primary); background: var(--primary-soft); border-color: #bdd1ff; }
.archive-status { margin-left: auto; padding: 3px 8px; background: #e8f5ee; color: #17684f; border-radius: 6px; font-size: 12px; }
.generation-options { position: relative; }
.generation-options summary { cursor: pointer; list-style: none; display: flex; align-items: center; gap: 6px; padding: 7px 10px; border: 1px solid var(--line-strong); border-radius: 7px; }
.generation-menu { display: grid; gap: 5px; padding: 6px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); position: absolute; z-index: 2; top: calc(100% + 4px); right: 0; min-width: max-content; box-shadow: var(--shadow-card); }
.generation-references { border-top: 1px solid var(--line); margin-top: 14px; padding-top: 12px; }
.reference-links { margin: 6px 0; padding: 0; list-style: none; }
.reference-links li { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.reference-links small { flex: none; }
.cloud .text-button { padding: 5px 0; text-align: left; border: 0; color: var(--primary); overflow-wrap: anywhere; }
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
