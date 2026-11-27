<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { importBook, previewBook, type ImportPreview } from '../api/shotBooks'

const router = useRouter()
const file = ref<File>()
const preview = ref<ImportPreview>()
const busy = ref(false)
const error = ref('')

function selectFile(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0]
  preview.value = undefined
  error.value = ''
}

async function submit(commit: boolean) {
  if (!file.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (commit) {
      const book = preview.value?.imported ? preview.value.book : await importBook(file.value)
      await router.push({ path: '/shot-books', query: { book: book.id } })
    } else {
      preview.value = await previewBook(file.value)
    }
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="shot-import">
    <RouterLink to="/shot-books">← 分镜管理</RouterLink>
    <h1>导入分镜生产文档</h1>
    <form class="shot-import-card" @submit.prevent="submit(false)">
      <label for="shot-workbook">Excel 工作簿（.xlsx，最大 10 MB）</label>
      <input id="shot-workbook" type="file" accept=".xlsx" :disabled="busy" @change="selectFile">
      <p>支持 tubeaifolw.storyboard.v1 格式。预览校验通过后可保存到本地数据库。</p>
      <button class="shot-primary" :disabled="!file || busy">校验并预览</button>
      <p v-if="busy" role="status">正在处理工作簿…</p>
      <p v-if="error" role="alert" class="shot-error">{{ error }}</p>
    </form>
    <section v-if="preview" class="shot-import-card">
      <h2>{{ preview.book.project_title }}</h2>
      <p>{{ preview.shots }} 个镜头 · {{ preview.cues }} 条字幕 · {{ preview.assets }} 个参考资产 · {{ preview.warnings }} 条审核提醒</p>
      <p v-if="preview.imported">该工作簿已导入，可打开现有记录。</p>
      <button class="shot-primary" :disabled="busy" @click="submit(true)">{{ preview.imported ? '打开分镜' : '确认导入' }}</button>
    </section>
  </div>
</template>

<style scoped>
.shot-import{max-width:740px;margin:0 auto;padding:32px 24px}
.shot-import h1{margin:14px 0 20px}
.shot-import-card{padding:22px;background:#fff;border:1px solid #e1e6ed;border-radius:12px;margin-bottom:16px}
.shot-import-card label,.shot-import-card input{display:block;margin-bottom:12px}
.shot-primary{background:#2448ba;color:#fff;border:0;border-radius:7px;padding:9px 15px;cursor:pointer}
.shot-primary:disabled{opacity:.5;cursor:default}
.shot-error{color:#a42335}
</style>
