<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { listChannels, type ChannelItem } from '../../api/channels'
import * as api from '../../api/publishing'

const props = defineProps<{ channel?: string; voice?: string }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const channels = ref<ChannelItem[]>([])
const channel = ref(props.channel || '')
const file = ref<File>()
const rows = ref<api.Summary[]>([])
const task = ref<api.Publication>()
const draft = ref<api.Kit>()
const busy = ref(false)
const message = ref('')
const imageId = ref('')
const src = ref('')
const running = computed(() => ['queued','running','cancelling'].includes(task.value?.status || ''))
const dirty = computed(() => JSON.stringify(task.value?.kit) !== JSON.stringify(draft.value))
const states: Record<string,string> = { queued:'排队中', running:'生成中', cancelling:'取消中', cancelled:'已取消', failed:'失败', uncertain:'待核对', completed:'已完成' }
const fields = { title:'视频标题', description:'简介', subscribe_cta:'订阅邀请', disclaimer:'免责声明', pinned_comment:'置顶评论' }
const design = { core_visual_concept:'核心创意', main_subject:'主体', composition:'构图', lighting_and_color:'光线与色彩', overall_visual_impact:'视觉效果' }
const typography = { text:'封面文案', font:'字体', color:'文字颜色', placement:'文字位置' }
let timer: ReturnType<typeof setTimeout> | undefined
let alive = true
let polling = false
function show(data?: api.Publication, preserveSelection = false) {
  const prev = task.value
  const sameRevision = Boolean(
    preserveSelection && prev && data && prev.id === data.id && prev.revision === data.revision,
  )
  const prevImageCount = prev?.images.length ?? 0
  task.value = data
  if (!sameRevision) {
    draft.value = data?.kit && JSON.parse(JSON.stringify(data.kit))
  }
  const images = data?.images || []
  const keepCurrentImage = preserveSelection
    && imageId.value
    && images.some(item => item.id === imageId.value)
    && images.length === prevImageCount
  if (!keepCurrentImage) {
    imageId.value = images[images.length - 1]?.id || ''
  }
}
function fail(err: unknown) {
  message.value = err instanceof Error ? err.message : '操作失败'
}
async function refresh() {
  rows.value = channel.value ? await api.history(channel.value, props.voice) : []
}
function schedulePoll() {
  clearTimeout(timer)
  if (alive && running.value && task.value) {
    const id = task.value.id
    timer = setTimeout(() => void poll(id), 2000)
  }
}
async function poll(id: string) {
  if (!alive || polling || busy.value || task.value?.id !== id) return
  polling = true
  try {
    const next = await api.detail(id)
    if (!alive || task.value?.id !== id) return
    show(next, true)
    if (!running.value) await refresh()
  } catch (err) {
    if (alive) fail(err)
  } finally {
    polling = false
    schedulePoll()
  }
}
async function perform(fn: () => Promise<void>) {
  if (busy.value) return
  clearTimeout(timer)
  busy.value = true
  message.value = ''
  try { await fn() } catch (err) { fail(err) }
  finally {
    busy.value = false
    schedulePoll()
  }
}
function select(id: string) {
  return perform(async () => {
    show(await api.detail(id))
    if (!running.value) await refresh()
  })
}
function loadChannel() {
  return perform(async () => {
    show()
    rows.value = []
    await refresh()
    if (rows.value.length) show(await api.detail(rows.value[0].id))
  })
}
function create() {
  return perform(async () => {
    show(await api.start(channel.value, props.voice, file.value))
    await refresh()
  })
}
function action(op: string) {
  return perform(async () => {
    show(await api.act(task.value!, op, op === 'edit' ? draft.value : undefined))
    await refresh()
  })
}
async function copy(value: string) {
  try { await navigator.clipboard.writeText(value); message.value = '已复制' } catch { message.value = '无法访问剪贴板，请手动复制' }
}
function download() {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([JSON.stringify(draft.value, null, 2)], { type: 'application/json' }))
  a.download = 'publish_kit.json'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
function close() {
  if (!dirty.value || window.confirm('放弃未保存的编辑？')) dialog.value?.close()
}
watch(imageId, async (id, _, cleanup) => {
  let stale = false
  cleanup(() => { stale = true; URL.revokeObjectURL(src.value); src.value = '' })
  if (!id || !task.value) return
  try {
    const url = await api.preview(task.value.id, id)
    if (stale) URL.revokeObjectURL(url)
    else src.value = url
  } catch (err) { if (!stale) fail(err) }
})
onMounted(async () => {
  dialog.value?.showModal()
  if (!props.channel) {
    try { channels.value = await listChannels() } catch (err) { fail(err) }
  }
  if (channel.value) await loadChannel()
})
onUnmounted(() => { alive = false; clearTimeout(timer) })
</script>

<template>
  <dialog ref="dialog" aria-label="发布套件与封面" @close="emit('close')" @cancel.prevent="close">
    <header><strong>发布套件与封面</strong><button @click="close">关闭</button></header>
    <main>
      <section>
        <select v-if="!props.channel" v-model="channel" :disabled="busy || dirty" @change="loadChannel">
          <option value="">选择频道</option><option v-for="ch in channels" :key="ch.id" :value="ch.id">{{ ch.name }}</option>
        </select>
        <span v-if="voice">使用本次配音的口播字幕</span>
        <input v-else type="file" accept=".srt" @change="file = ($event.target as HTMLInputElement).files?.[0]" />
        <button class="primary" :disabled="busy || running || dirty || !channel || (!voice && !file)" @click="create">生成发布套件</button>
      </section>
      <select v-if="rows.length" aria-label="发布记录" :value="task?.id" :disabled="busy || dirty" @change="select(($event.target as HTMLSelectElement).value)">
        <option v-for="row in rows" :key="row.id" :value="row.id">{{ row.title }} · {{ new Date(row.updated_at).toLocaleString() }} · {{ states[row.status] }}</option>
      </select>
      <p v-else-if="!busy">先在频道中上传风格圣经，启用发布套件 JSON 与封面图片提示词。生成套件后可编辑并确认生图。</p>
      <p v-if="message" role="status">{{ message }}</p>
      <template v-if="task">
        <section>
          <b>{{ task.role === 'publish_kit' ? '发布套件' : '封面' }} · {{ states[task.status] }}</b>
          <small>{{ task.provider }} · 套件版本 {{ task.revision }}</small>
          <button v-if="running" :disabled="busy || task.status === 'cancelling'" @click="action('cancel')">取消</button>
          <button v-else-if="!draft" :disabled="busy" @click="action('retry')">重试套件</button>
        </section>
        <p v-if="task.stale" role="alert">字幕或频道圣经已变化或不可用，以下是历史版本。请检查输入并重新生成套件。</p>
        <p v-if="task.error" role="alert">{{ task.error }}</p>
        <section v-if="task.status === 'uncertain'">
          <small>工作目录 · publishing/{{ task.id }}/{{ task.run_id }}/work</small>
          <button :disabled="busy" @click="action('reconcile')">重新检查本地产物</button>
          <button :disabled="busy" @click="action('acknowledge')">已人工核对，允许再次生图</button>
        </section>
        <template v-if="draft">
          <section>
            <button @click="copy(api.description(draft))">复制完整简介（含章节）</button>
            <button :disabled="dirty" @click="download">导出 JSON</button>
          </section>
          <fieldset :disabled="busy || running || task.status === 'uncertain' || task.stale">
            <label v-for="(label,key) in fields" :key="key">{{ label }}
              <button @click.prevent="copy(draft[key])">复制</button>
              <textarea v-model="draft[key]" :rows="key === 'description' ? 6 : 2" />
            </label>
            <label>标签（逗号分隔） <button @click.prevent="copy(draft.tags.join(', '))">复制</button>
              <input :value="draft.tags.join(',')" @input="draft.tags = ($event.target as HTMLInputElement).value.split(',')" />
            </label>
            <section>章节 · 字幕序位 / 起点毫秒 / 显示时间 / 标题 <button @click="copy(api.chapterText(draft))">复制</button></section>
            <div v-for="(ch,i) in draft.chapters" :key="i" class="chapter">
              <input v-model.number="ch.cue_order" aria-label="字幕序位" type="number" min="1" :disabled="i === 0" />
              <input v-model.number="ch.start_ms" aria-label="毫秒" type="number" min="0" :disabled="i === 0" />
              <small>{{ api.timestamp(ch.start_ms) }}</small>
              <input v-model="ch.title" aria-label="章节标题" />
              <button :disabled="!i" @click="draft.chapters.splice(i,1)">移除</button>
            </div>
            <button @click="draft.chapters.push({cue_order:1,start_ms:0,title:''})">添加章节</button>
            <section><strong>封面设计方案</strong><button @click="copy(JSON.stringify(draft.thumbnail_concept,null,2))">复制方案</button></section>
            <label v-for="(label,key) in design" :key="key">{{ label }}<textarea v-model="draft.thumbnail_concept[key]" rows="3" /></label>
            <label v-for="(label,key) in typography" :key="key">{{ label }}<input v-model="draft.thumbnail_concept.typography[key]" /></label>
            <label>排除项（每行一条）<textarea :value="draft.thumbnail_concept.avoid.join('\n')" @input="draft.thumbnail_concept.avoid = ($event.target as HTMLTextAreaElement).value.split('\n')" /></label>
            <section v-if="dirty"><button class="primary" @click="action('edit')">校验并保存新版本</button><button @click="show(task)">撤销修改</button></section>
            <section v-else><button class="primary" @click="action('thumbnail')">确认方案并{{ task.images.length ? '重新' : '' }}生成封面</button><small>每次调用生图工具可能产生费用</small></section>
          </fieldset>
          <section v-if="task.images.length">
            <select v-model="imageId" aria-label="历史封面">
              <option v-for="(img,i) in task.images" :key="img.id" :value="img.id">封面 {{ i+1 }} · 套件 v{{ img.revision }} {{ img.revision !== task.revision ? '（旧版）' : '' }} · {{ img.width }}×{{ img.height }}</option>
            </select>
            <a v-if="src" :href="src" download="thumbnail.png">下载 PNG</a>
          </section>
          <div v-if="src" class="preview">
            <img :src="src" alt="生成的封面" />
            <div v-if="task.images.find(img => img.id === imageId)?.revision === task.revision && !dirty">
              <small>请核对封面文字与位置</small>
              <h3>{{ draft.thumbnail_concept.typography.text }}</h3>
              {{ draft.thumbnail_concept.typography.placement }}
            </div>
            <small v-else>此图对应之前的方案</small>
          </div>
        </template>
      </template>
    </main>
  </dialog>
</template>

<style scoped>
dialog{width:min(840px,94vw);max-height:90vh;padding:0;border:1px solid #8885;border-radius:16px;background:var(--surface,#fff);color:var(--text,#202a38)}
dialog::backdrop{background:#11182766}
header,section{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{position:sticky;top:0;background:inherit;justify-content:space-between;padding:14px 22px;border-bottom:1px solid #8884;z-index:2}
main,fieldset{display:grid;gap:14px;min-width:0}
main{padding:20px}
fieldset{padding:0;border:none;margin:0}
button,input,select,textarea{font:inherit;color:inherit;background:transparent;border:1px solid #8886;border-radius:8px;padding:8px;min-width:0;max-width:100%;box-sizing:border-box}
button{cursor:pointer}
button:disabled{opacity:.5;cursor:default}
button.primary{background:#285bbb;color:white;border:none;padding:10px 14px}
label input,textarea,img{display:block;width:100%;margin-top:6px}
textarea{resize:vertical;line-height:1.5}
label button{font-size:12px;padding:3px 8px}
.preview{display:grid;grid-template-columns:2fr 1fr;gap:16px;align-items:center;overflow-wrap:anywhere}
.chapter{display:grid;grid-template-columns:12% 18% auto 1fr auto;gap:6px;align-items:center}
p{margin:0;padding:10px;background:#8599c21c;border-radius:8px;overflow-wrap:anywhere}
p[role]{position:sticky;top:70px;background:#fff2d7;color:#773a12;z-index:1}
</style>
