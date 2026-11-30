<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import { Check, FileSpreadsheet, Upload, X } from 'lucide-vue-next'
import { importBook, previewBook, type ImportPreview, type ShotBook } from '../../api/shotBooks'

const emit = defineEmits<{ close: []; imported: [book: ShotBook] }>()
const dialog = ref<HTMLDialogElement>()
const file = ref<File>()
const preview = ref<ImportPreview>()
const action = ref<'preview' | 'import'>()
const error = ref('')
const dragging = ref(false)
const previewHeading = ref<HTMLElement>()

onMounted(() => dialog.value?.showModal())

function close() {
  if (!action.value) dialog.value?.close()
}

function chooseFile(next?: File) {
  if (!next || action.value) return
  if (!next.name.toLowerCase().endsWith('.xlsx') || next.size > 10 * 1024 * 1024 || !next.size) {
    error.value = '请选择非空的 .xlsx 工作簿，文件大小不得超过 10 MB。' + (file.value ? '当前工作簿未更换。' : '')
    return
  }
  error.value = ''
  preview.value = undefined
  file.value = next
}

function selectFile(event: Event) {
  const input = event.target as HTMLInputElement
  chooseFile(input.files?.[0])
  input.value = ''
}

function dropFile(event: DragEvent) {
  dragging.value = false
  chooseFile(event.dataTransfer?.files[0])
}

async function submit(commit: boolean) {
  if (!file.value || action.value || (commit && !preview.value)) return
  action.value = commit ? 'import' : 'preview'
  error.value = ''
  try {
    if (commit) {
      const book = preview.value?.imported ? preview.value.book : await importBook(file.value)
      emit('imported', book)
    } else {
      preview.value = await previewBook(file.value)
    }
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    action.value = undefined
    await nextTick()
    previewHeading.value?.focus()
  }
}
</script>

<template>
  <dialog ref="dialog" class="shot-import-drawer" aria-labelledby="shot-import-title" @cancel.prevent="close" @close="emit('close')">
    <header class="import-header">
      <div>
        <h2 id="shot-import-title">导入分镜</h2>
        <p>校验工作簿后导入镜头、字幕和参考资产。</p>
      </div>
      <button type="button" class="close-import" aria-label="关闭导入分镜" :disabled="!!action" autofocus @click="close"><X :size="18" aria-hidden="true" /></button>
    </header>
    <div class="import-body">
      <ol class="steps" aria-label="导入步骤">
        <li :aria-current="!preview ? 'step' : undefined">
          <Check v-if="preview" :size="16" /><span v-else>1</span> 校验工作簿
        </li>
        <li :aria-current="preview ? 'step' : undefined"><span>2</span> 确认导入</li>
      </ol>
      <form class="import-card" @submit.prevent="submit(false)">
        <label class="drop-zone" :class="{ dragging, locked: action }" @dragover.prevent="dragging = !action"
          @dragleave="dragging = false" @drop.prevent="dropFile">
          <input class="file-input" type="file" accept=".xlsx" :disabled="!!action" @change="selectFile">
          <component :is="file ? FileSpreadsheet : Upload" :size="27" />
          <strong>{{ file?.name || '选取或拖入 Excel 工作簿' }}</strong>
          <small>{{ file ? '点击或拖入以更换文件' : '.xlsx · 最大 10 MB · tubeaifolw.storyboard.v1' }}</small>
        </label>
        <p v-if="error && !preview" class="import-error" role="alert">{{ error }}</p>
        <button v-if="!preview" class="primary" :disabled="!file || !!action">{{ action === 'preview' ? '正在校验…' : '校验并预览' }}</button>
      </form>
      <section v-if="preview" class="import-card">
        <div class="preview-heading"><h2 ref="previewHeading" tabindex="-1">{{ preview.book.project_title }}</h2>
          <span><Check :size="15" /> {{ preview.imported ? '已导入' : '校验通过' }}</span></div>
        <p>{{ [preview.book.source_name, preview.book.aspect_ratio].filter(Boolean).join(' · ') }}</p>
        <dl class="metrics">
          <div><dt>镜头</dt><dd>{{ preview.shots }}</dd></div>
          <div><dt>字幕</dt><dd>{{ preview.cues }}</dd></div>
          <div><dt>参考资产</dt><dd>{{ preview.assets }}</dd></div>
          <div><dt>审核提醒</dt><dd>{{ preview.warnings }}</dd></div>
        </dl>
        <p v-if="error" class="import-error" role="alert">{{ error }}</p>
        <button class="primary" :disabled="!!action" @click="submit(true)">
          {{ action === 'import' ? '正在保存…' : preview.imported ? '打开现有分镜' : '确认导入' }}
        </button>
      </section>
    </div>
  </dialog>
</template>

<style scoped>
.shot-import-drawer { position: fixed; inset: 0 0 0 auto; margin: 0; box-sizing: border-box; width: min(520px, 100%); height: 100%; max-width: none; max-height: none; padding: 0; border: 0; background: var(--surface); color: var(--ink); box-shadow: -8px 0 30px #0002; }
.shot-import-drawer[open] { display: flex; flex-direction: column; animation: import-drawer-slide .18s ease-out; }
.shot-import-drawer::backdrop { background: #19253745; }
:global(body:has(.shot-import-drawer[open])) { overflow: hidden; }
@keyframes import-drawer-slide { from { transform: translateX(100%); } }
@media (prefers-reduced-motion: reduce) { .shot-import-drawer[open] { animation: none; } }
.import-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 16px 18px; border-bottom: 1px solid var(--line); }
.import-header h2 { margin: 0; font-size: 20px; }
.import-header p { margin: 4px 0 0; color: var(--ink-soft); font-size: 13px; }
.close-import { display: inline-grid; place-items: center; flex: none; width: 36px; height: 36px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: inherit; cursor: pointer; }
.close-import:hover:not(:disabled) { background: var(--surface-soft); }
.close-import:disabled { opacity: .52; cursor: default; }
.import-body { flex: 1; overflow: auto; overscroll-behavior: contain; padding: 16px 18px; }
.preview-heading span, .steps li { display: inline-flex; gap: 7px; align-items: center; }
.steps { list-style: none; padding: 0; margin: 0 0 14px; display: flex; gap: 10px; flex-wrap: wrap; }
.steps li { padding: 6px 10px; color: var(--ink-soft); border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
.steps li[aria-current] { color: #1747a7; background: var(--primary-soft); border-color: #bdd1ff; font-weight: 650; }
.steps span { width: 18px; text-align: center; }
.import-card { padding: 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 13px; margin-bottom: 14px; box-shadow: var(--shadow-card); }
.drop-zone { display: grid; position: relative; justify-items: center; gap: 8px; padding: 26px 14px; border: 1px dashed var(--line-strong); background: var(--surface-soft); border-radius: 9px; cursor: pointer; text-align: center; overflow-wrap: anywhere; }
.drop-zone:hover, .drop-zone.dragging { background: var(--primary-soft); border-color: var(--primary); }
.drop-zone.locked { cursor: default; }
.drop-zone:focus-within { outline: 2px solid var(--primary); outline-offset: 3px; }
.drop-zone svg { color: var(--primary); }
.drop-zone small, .preview-heading + p, dt { color: var(--ink-soft); }
.file-input { position: absolute; opacity: 0; width: 1px; height: 1px; }
.primary { margin-top: 14px; padding: 8px 13px; background: var(--primary); color: white; border: 1px solid var(--primary); border-radius: 8px; cursor: pointer; }
.primary:disabled { opacity: .52; cursor: default; }
.preview-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.preview-heading h2 { margin: 0; font-size: 20px; overflow-wrap: anywhere; }
.preview-heading span { color: #176044; background: #eaf8f1; padding: 5px 7px; border-radius: 6px; font-size: 12px; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(100px, 1fr)); gap: 8px; margin: 12px 0 0; }
.metrics div { padding: 10px; background: var(--surface-soft); border-radius: 7px; }
.metrics dd { margin: 3px 0 0; font-size: 21px; font-weight: 650; }
.import-error { color: #a42335; background: #fff0f2; padding: 9px; border-radius: 7px; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
