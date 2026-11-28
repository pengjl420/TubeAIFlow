<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import ShotCloudTest from '../components/common/ShotCloudTest.vue'
import { getBook, getShot, listBooks, saveShot, type BookDetails, type ShotBook, type ShotDetails, type ShotFields } from '../api/shotBooks'

const sources = { generate_image: '生成图片', source_asset: '外部素材', reuse_shot: '复用镜头' }
const fields: { key: keyof ShotFields; label: string; rows: number; empty?: string }[] = [
  { key: 'image_prompt', label: '图片生成提示词', rows: 5, empty: '此镜头未填写图片生成提示词' },
  { key: 'motion_prompt', label: '视频生成提示词', rows: 5, empty: '此镜头未填写视频生成提示词' },
  { key: 'negative_prompt', label: '图片负向提示词', rows: 2, empty: '此镜头未填写图片负向提示词' },
  { key: 'visual_description', label: '画面描述', rows: 3 },
  { key: 'review_note', label: '审核备注', rows: 3 },
]
const route = useRoute()
const router = useRouter()
const books = ref<ShotBook[]>([])
const book = ref<BookDetails>()
const detail = ref<ShotDetails>()
const draft = ref<ShotFields>()
const shotHeading = ref<HTMLElement>()
const query = ref('')
const source = ref('')
const selected = ref('')
const page = ref(1)
const loading = ref(false)
const fetchingShot = ref(false)
const saving = ref(false)
const feedback = ref('')
const error = ref('')
const pageSize = 25
let detailRequest = 0

const filtered = computed(() => {
  const term = query.value.trim().toLowerCase()
  return (book.value?.shots || []).filter(shot =>
    (!source.value || shot.visual_source === source.value) &&
    [shot.shot_id, String(shot.shot_order), shot.visual_description].some(value => value.toLowerCase().includes(term)),
  )
})
const pages = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize)))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize, page.value * pageSize))
const dirty = computed(() => fields.some(({ key }) => draft.value?.[key] !== detail.value?.shot[key]))
const shotIssues = computed(() => book.value?.issues.filter(issue => issue.object_id === selected.value) || [])

watch([query, source], () => { page.value = 1 })
watch(pages, count => { page.value = Math.min(page.value, count) })
onBeforeRouteLeave(() => !saving.value && confirmDiscard())
onMounted(refresh)

function confirmDiscard() {
  return !dirty.value || window.confirm('当前镜头有未保存的更改，是否放弃？')
}

function time(ms: number) {
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(value => String(value).padStart(2, '0')).join(':') + '.' + String(ms % 1000).padStart(3, '0')
}

async function refresh() {
  loading.value = true
  error.value = ''
  try {
    books.value = await listBooks()
    const id = books.value.find(item => item.id === route.query.book)?.id || books.value[0]?.id
    if (id) await openBook(id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

async function openBook(id: string) {
  error.value = ''
  try {
    const data = await getBook(id)
    book.value = data
    query.value = ''
    source.value = ''
    page.value = 1
    await router.replace({ query: { book: id } })
    await openShot(data.shots[0]?.shot_id || '', true)
  } catch (reason) {
    error.value = (reason as Error).message
  }
}

async function pickBook(event: Event) {
  const control = event.target as HTMLSelectElement
  const id = control.value
  if (saving.value || !confirmDiscard()) {
    control.value = book.value?.book.id || ''
    return
  }
  loading.value = true
  await openBook(id)
  control.value = book.value?.book.id || ''
  loading.value = false
}

async function openShot(id: string, discard = false) {
  if (!book.value || !id || saving.value || (!discard && !confirmDiscard())) return
  const request = ++detailRequest
  selected.value = id
  detail.value = undefined
  draft.value = undefined
  fetchingShot.value = true
  feedback.value = ''
  error.value = ''
  try {
    const data = await getShot(book.value.book.id, id)
    if (request !== detailRequest) return
    detail.value = data
    draft.value = { ...data.shot }
    if (!discard) {
      await nextTick()
      if (request !== detailRequest) return
      const heading = shotHeading.value
      const bounds = heading?.getBoundingClientRect()
      if (bounds && (bounds.top < 0 || bounds.bottom > window.innerHeight)) {
        heading?.scrollIntoView({ block: 'start' })
      }
    }
  } catch (reason) {
    if (request === detailRequest) error.value = (reason as Error).message
  } finally {
    if (request === detailRequest) fetchingShot.value = false
  }
}

async function save() {
  if (!book.value || !detail.value || !draft.value || saving.value) return
  saving.value = true
  feedback.value = ''
  error.value = ''
  const update = Object.fromEntries(fields.map(({ key }) => [key, draft.value?.[key]])) as unknown as ShotFields
  try {
    const shot = await saveShot(book.value.book.id, detail.value.shot.shot_id, update)
    detail.value.shot = shot
    const index = book.value.shots.findIndex(item => item.shot_id === shot.shot_id)
    if (index >= 0) book.value.shots[index] = shot
    feedback.value = '已保存到本地数据库'
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="shot-workspace">
    <header class="heading">
      <h1>分镜管理</h1>
      <RouterLink class="shot-primary" to="/shot-books/import">导入分镜</RouterLink>
    </header>
    <p v-if="loading" role="status">正在读取分镜…</p>
    <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
    <button v-if="error && !book && !loading" @click="refresh">重新读取</button>
    <section v-if="!loading && !error && !books.length" class="panel">
      <h2>还没有分镜文档</h2>
      <p>导入一份 Excel 分镜生产文档，开始按视频管理镜头。</p>
    </section>
    <section v-if="books.length" class="panel book-header">
      <label>视频<select :value="book?.book.id || ''" :disabled="loading || saving" @change="pickBook">
        <option v-if="!book" value="" disabled>选择视频</option>
        <option v-for="item in books" :key="item.id" :value="item.id">{{ item.project_title }} · {{ item.workbook_name }}</option>
      </select></label>
      <template v-if="book">
        <p>{{ book.book.source_name }} · {{ book.book.aspect_ratio }} · {{ book.shots.length }} 个镜头 · {{ book.issues.length }} 条审核提醒</p>
        <details v-if="book.issues.length">
          <summary>查看全部审核提醒</summary>
          <ul class="issue-list"><li v-for="issue in book.issues" :key="issue.issue_order">
            <button v-if="book.shots.some(shot => shot.shot_id === issue.object_id)" :disabled="loading || saving" @click="openShot(issue.object_id)">{{ issue.object_id }}</button>
            <span v-else>{{ issue.object_id }}</span> · {{ issue.detail }}
          </li></ul>
        </details>
      </template>
    </section>
    <div v-if="book" class="workspace-grid">
      <section class="panel shot-list" aria-label="镜头列表">
        <div class="filters">
          <input v-model="query" type="search" aria-label="搜索镜头" placeholder="搜索编号或画面描述">
          <select v-model="source" aria-label="视觉来源">
            <option value="">全部来源</option>
            <option v-for="(label, value) in sources" :key="value" :value="value">{{ label }}</option>
          </select>
        </div>
        <div v-if="!filtered.length" class="empty">没有匹配的镜头</div>
        <button v-for="shot in visible" :key="shot.shot_id" class="shot-row" :class="{ selected: selected === shot.shot_id }"
          :aria-pressed="selected === shot.shot_id" :disabled="loading || saving" @click="openShot(shot.shot_id)">
          <span><strong>{{ shot.shot_id }}</strong><small>{{ sources[shot.visual_source] }}</small></span>
          <span>{{ shot.visual_description }}</span>
          <small>{{ time(shot.start_ms) }} · {{ shot.duration_ms / 1000 }} 秒</small>
        </button>
        <footer v-if="filtered.length" class="pagination">
          <button :disabled="page <= 1" @click="page--">上一页</button>
          <span>{{ page }} / {{ pages }} · {{ filtered.length }} 镜</span>
          <button :disabled="page >= pages" @click="page++">下一页</button>
        </footer>
      </section>
      <section class="panel details-panel" aria-label="镜头详情">
        <p v-if="fetchingShot" role="status">正在读取镜头…</p>
        <template v-if="detail && draft">
          <div class="heading">
            <h2 ref="shotHeading">{{ detail.shot.shot_id }}</h2>
            <span>{{ sources[detail.shot.visual_source] }}</span>
          </div>
          <p>{{ time(detail.shot.start_ms) }} – {{ time(detail.shot.end_ms) }} · {{ detail.shot.duration_ms / 1000 }} 秒</p>
          <button v-if="detail.shot.reuse_shot_id" :disabled="saving || loading" @click="openShot(detail.shot.reuse_shot_id)">打开复用镜头 {{ detail.shot.reuse_shot_id }}</button>
          <form @submit.prevent="save">
            <label v-for="field in fields" :key="field.key" class="editor">
              {{ field.label }}
              <textarea v-model="draft[field.key]" :rows="field.rows" :placeholder="field.empty"
                maxlength="32767" :disabled="saving" />
            </label>
            <button class="shot-primary" :disabled="!dirty || saving || loading">{{ saving ? '保存中…' : '保存更改' }}</button>
            <span v-if="feedback && !dirty" class="feedback" role="status">{{ feedback }}</span>
          </form>
          <details>
            <summary>关联字幕（{{ detail.cues.length }}）</summary>
            <ul class="issue-list"><li v-for="cue in detail.cues" :key="cue.cue_id">{{ time(cue.start_ms) }} · {{ cue.text_original }}</li></ul>
          </details>
          <details v-if="detail.references.length">
            <summary>参考资产（{{ detail.references.length }}）</summary>
            <ul><li v-for="asset in detail.references" :key="asset.asset_id">
              <strong>{{ asset.display_name }}</strong> · {{ asset.variant_key }} · {{ asset.reference_mode === 'generate' ? '生成' : '人工提供' }}
              <p>{{ asset.usage_note }}</p><p>{{ asset.reference_prompt || asset.source_note }}</p>
            </li></ul>
          </details>
          <details v-if="shotIssues.length">
            <summary>审核提醒（{{ shotIssues.length }}）</summary>
            <ul><li v-for="issue in shotIssues" :key="issue.issue_order">{{ issue.detail }}</li></ul>
          </details>
        </template>
        <ShotCloudTest v-if="detail?.shot.shot_id === selected && detail.shot.visual_source === 'generate_image'"
          :key="`${book.book.id}/${selected}`" :book-id="book.book.id" :shot-id="selected"
          :disabled="dirty || saving || loading" :reference-count="detail.references.length" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.shot-workspace{padding:28px;max-width:1500px;margin:auto}
.heading,.pagination,.shot-row>span:first-child{display:flex;justify-content:space-between;align-items:center;gap:12px}
.heading h1{margin:0 0 14px}.heading h2{margin:0;font-size:22px}
.details-panel h2{scroll-margin-top:16px}
.panel{background:#fff;border:1px solid #e1e6ed;border-radius:12px;padding:16px;min-width:0}
.book-header{margin:12px 0}.book-header label{display:flex;align-items:center;gap:10px}
.book-header select{max-width:90%}.book-header p{margin:10px 0;color:#526078}
.workspace-grid{display:grid;grid-template-columns:minmax(260px, .85fr) minmax(360px, 1.5fr);gap:14px;align-items:start}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:8px}.filters input{flex:1;min-width:130px}
select,.filters input,textarea{color:inherit;border:1px solid #cdd5e1;border-radius:6px;background:#fff;padding:8px;font:inherit}
.shot-row{width:100%;display:grid;gap:5px;background:#fff;text-align:left;border:0;border-bottom:1px solid #edf0f5;padding:10px;cursor:pointer;color:#263149}
.shot-row:hover,.shot-row.selected{background:#edf2ff}.shot-row.selected{box-shadow:inset 3px 0 #2448ba}
.shot-row small{color:#526078}.shot-row span{overflow-wrap:anywhere}
.pagination{margin-top:12px}.pagination button,.details-panel button:not(.shot-primary){cursor:pointer}
.editor{display:grid;gap:5px;margin-top:12px}.editor textarea{width:100%;box-sizing:border-box;resize:vertical}
.editor textarea[placeholder]{field-sizing:content;min-height:4.5em}
.details-panel{overflow-wrap:anywhere}.details-panel details{margin:8px 0}.issue-list{max-height:240px;overflow:auto}
summary{cursor:pointer}.details-panel form>.shot-primary{margin-top:12px}
.shot-primary,:deep(.shot-primary){display:inline-block;background:#2448ba;color:#fff;border:0;border-radius:7px;padding:9px 15px;text-decoration:none;cursor:pointer}
.shot-primary:disabled,:deep(.shot-primary:disabled){opacity:.5;cursor:default}
.shot-error,:deep(.shot-error){color:#a42335}.feedback{margin-left:10px;color:#21643c}.empty{padding:12px}
@media(max-width:920px){.workspace-grid{grid-template-columns:1fr}.shot-workspace{padding:16px}}
@media(min-width:921px){.shot-list{position:sticky;top:16px;max-height:calc(100vh - 32px);overflow:auto}}
</style>
