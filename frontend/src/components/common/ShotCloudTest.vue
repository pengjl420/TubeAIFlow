<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import type { ShotBook } from '../../api/shotBooks'

const props = defineProps<{ book: ShotBook; shotId: string; prompt: string; negative: string; referenceCount: number }>()
type Workflow = Record<string, { class_type: string; inputs: Record<string, unknown> }>
interface ComfyImage { filename: string; subfolder: string; type: string }
interface History {
  status?: { status_str?: string; completed?: boolean }
  outputs?: Record<string, { images?: ComfyImage[] }>
}

const endpoint = ref('')
const workflowFile = ref<File>()
const positiveNode = ref('')
const negativeNode = ref('')
const status = ref('')
const error = ref('')
const submitBusy = ref(false)
const checking = ref(false)
const images = ref<string[]>([])
const job = ref<{ id: string; base: string; label: string; submittedAt: number }>()
const finished = ref(false)
const uncertain = ref(false)
const positive = computed(() => [props.book.style_prompt, props.prompt].filter(Boolean).join('\n\n'))
const negative = computed(() => [props.book.style_negative_prompt, props.negative].filter(Boolean).join('\n\n'))
let timer: number | undefined
let disposed = false

onBeforeUnmount(() => {
  disposed = true
  window.clearTimeout(timer)
})

function baseUrl() {
  const url = new URL(endpoint.value.trim())
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('请填写 HTTP(S) ComfyUI 服务地址，地址中无需填写凭证、查询参数或片段。')
  }
  return url.href.replace(/\/+$/, '')
}

function injectText(workflow: Workflow, id: string, value: string) {
  const node = workflow[id.trim()]
  if (!node || typeof node.class_type !== 'string' || typeof node.inputs?.text !== 'string') {
    throw new Error(`节点 ${id} 缺少可替换的 inputs.text，请检查 API 工作流和节点 ID。`)
  }
  node.inputs.text = value
}

async function checkJob() {
  const current = job.value
  if (!current || finished.value || checking.value || disposed) return
  window.clearTimeout(timer)
  checking.value = true
  error.value = ''
  try {
    const response = await fetch(`${current.base}/history/${encodeURIComponent(current.id)}`, {
      cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(12000),
    })
    if (!response.ok) throw new Error(`查询 ComfyUI 失败（HTTP ${response.status}）`)
    const history: History | undefined = (await response.json())[current.id]
    if (!history) {
      if (Date.now() - current.submittedAt < 10 * 60 * 1000) {
        status.value = '已提交，等待云端结果…'
        timer = window.setTimeout(() => void checkJob(), 3000)
      } else {
        status.value = '自动查询已暂停，可手动查询结果。'
      }
      return
    }
    if (history.status?.status_str === 'error') {
      finished.value = true
      throw new Error('ComfyUI 执行失败，请在远端查看节点错误。')
    }
    images.value = Object.values(history.outputs || {}).flatMap(output => output.images || []).map(image => {
      const params = new URLSearchParams({
        filename: image.filename, subfolder: image.subfolder, type: image.type,
      })
      return `${current.base}/view?${params}`
    })
    finished.value = true
    status.value = images.value.length ? `生成完成，共 ${images.value.length} 张图` : '执行结束，工作流未返回图片。'
  } catch (reason) {
    status.value = finished.value ? '执行失败' : '结果查询中断'
    error.value = (reason as Error).message
  } finally {
    checking.value = false
  }
}

async function submit() {
  if (!workflowFile.value || submitBusy.value || (job.value && !finished.value)) return
  if (uncertain.value && !window.confirm('上次提交状态未知。请先确认云端队列，再继续提交。')) return
  const text = positive.value
  const excluded = negative.value
  const label = `${props.book.project_title} / ${props.shotId}`
  const positiveId = positiveNode.value.trim()
  const negativeId = negativeNode.value.trim()
  submitBusy.value = true
  error.value = ''
  let sent = false
  try {
    const base = baseUrl()
    if (workflowFile.value.size > 2 * 1024 * 1024) throw new Error('API 工作流不能超过 2 MB。')
    if (positiveId === negativeId) throw new Error('正向和负向节点必须不同。')
    const workflow: Workflow = JSON.parse(await workflowFile.value.text())
    injectText(workflow, positiveId, text)
    if (negativeId) injectText(workflow, negativeId, excluded)
    job.value = undefined
    images.value = []
    status.value = '正在提交到 ComfyUI…'
    sent = true
    uncertain.value = false
    const response = await fetch(`${base}/prompt`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: workflow }), redirect: 'error', signal: AbortSignal.timeout(15000),
    })
    if (response.status === 400) {
      sent = false
      const data = await response.json().catch(() => ({}))
      throw new Error(data.error?.message || '工作流校验失败，请检查云端模型和节点。')
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const { prompt_id: id } = await response.json()
    if (typeof id !== 'string' || !id) throw new Error('ComfyUI 未返回任务 ID。')
    job.value = { id, base, label, submittedAt: Date.now() }
    finished.value = false
    status.value = '已提交，等待云端结果…'
    void checkJob()
  } catch (reason) {
    uncertain.value ||= sent
    status.value = sent ? '提交状态未知' : '未提交'
    error.value = sent
      ? `请先在 ComfyUI 队列确认是否已接收，再重新提交。检查服务地址、连接及跨域设置。${(reason as Error).message}`
      : (reason as Error).message
  } finally {
    submitBusy.value = false
  }
}
</script>

<template>
  <section class="cloud-test">
    <h2>云 GPU 测试</h2>
    <p>通过已启动的云端 ComfyUI 执行单镜出图。API 工作流中需配置所用 FLUX Klein 模型和图像输出节点，并允许 TubeAiFolw 页面来源访问。</p>
    <form @submit.prevent="submit">
      <label>ComfyUI 服务地址<input v-model="endpoint" type="url" placeholder="https://gpu.example.com/comfyui" required></label>
      <label>API 格式工作流（.json）<input type="file" accept=".json,application/json" required @change="workflowFile = ($event.target as HTMLInputElement).files?.[0]"></label>
      <div class="nodes">
        <label>正向文本节点 ID<input v-model="positiveNode" required></label>
        <label>负向文本节点 ID（可选）<input v-model="negativeNode"></label>
      </div>
      <p v-if="referenceCount">此镜有 {{ referenceCount }} 个参考资产。如需使用参考图，请先在云端工作流中配置对应图片。</p>
      <details><summary>查看本次提示词</summary><p>{{ positive }}</p><p v-if="negativeNode.trim() && negative">负向 · {{ negative }}</p></details>
      <button class="shot-primary" :disabled="submitBusy || !prompt.trim() || (!!job && !finished)">提交当前镜头测试</button>
    </form>
    <p v-if="status" role="status">{{ status }}</p>
    <p v-if="job">{{ job.label }} · {{ job.id }}</p>
    <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
    <button v-if="job && !finished" type="button" :disabled="checking" @click="checkJob">查询结果</button>
    <div v-if="images.length" class="previews">
      <a v-for="(url, index) in images" :key="index" :href="url" target="_blank" rel="noopener noreferrer">
        <img :src="url" :alt="`测试结果 ${index + 1}`" loading="lazy">
      </a>
    </div>
  </section>
</template>

<style scoped>
.cloud-test{border-top:1px solid #e1e6ed;padding-top:15px;margin-top:20px}
.cloud-test h2{font-size:17px;margin:0}
.cloud-test label{display:grid;gap:5px;margin:10px 0}
.cloud-test input{width:100%;min-width:0;padding:8px;border:1px solid #cdd5e1;border-radius:6px}
.nodes,.previews{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:9px}
.cloud-test details{margin:12px 0;overflow-wrap:anywhere}
.previews img{width:100%;border-radius:8px}
</style>
