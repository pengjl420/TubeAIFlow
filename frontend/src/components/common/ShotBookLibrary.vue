<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight, FileSpreadsheet, Search } from 'lucide-vue-next'
import type { ShotBook } from '../../api/shotBooks'

const props = defineProps<{ books: ShotBook[]; loading: boolean; hasError: boolean }>()
const bookQuery = defineModel<string>({ required: true })
const matchingBooks = computed(() => {
  const term = bookQuery.value.trim().toLowerCase()
  return props.books.filter(item => [item.project_title, item.workbook_name, item.source_name]
    .some(value => value.toLowerCase().includes(term)))
})
</script>

<template>
  <section v-if="!loading && !hasError && !books.length" class="panel empty-library">
    <FileSpreadsheet :size="32" />
    <h2>还没有分镜文档</h2>
    <p>导入 Excel 工作簿后，即可逐镜编辑提示词和生成素材。</p>
  </section>

  <section v-if="books.length" class="panel book-library" aria-labelledby="book-library-title">
    <div class="heading">
      <h2 id="book-library-title">分镜文档 <small>{{ matchingBooks.length }} / {{ books.length }}</small></h2>
      <label class="book-search">
        <Search :size="16" aria-hidden="true" />
        <input v-model="bookQuery" type="search" aria-label="搜索分镜文档" placeholder="搜索标题、文件名或来源">
      </label>
    </div>
    <ul v-if="matchingBooks.length" class="book-list">
      <li v-for="item in matchingBooks" :key="item.id">
        <RouterLink class="book-row" :to="{ path: '/shot-books', query: { book: item.id } }">
          <FileSpreadsheet class="book-icon" :size="20" aria-hidden="true" />
          <span class="book-row-text">
            <strong>{{ item.project_title }}</strong>
            <small class="book-meta">
              <span>{{ item.workbook_name }}</span>
              <span v-if="item.source_name">{{ item.source_name }}</span>
              <span v-if="item.aspect_ratio">{{ item.aspect_ratio }}</span>
            </small>
          </span>
          <ChevronRight class="book-chevron" :size="18" aria-hidden="true" />
        </RouterLink>
      </li>
    </ul>
    <p v-else class="empty" role="status">没有匹配的分镜文档。</p>
  </section>
</template>

<style scoped>
.heading, .book-meta { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.book-meta, small { color: var(--ink-soft); }
.heading { justify-content: space-between; }
.panel { min-width: 0; padding: 18px; background: var(--surface); border: 1px solid var(--line); border-radius: 13px; box-shadow: var(--shadow-card); }
.book-meta { gap: 4px 12px; font-size: 12px; }
.empty { padding: 10px; color: var(--ink-soft); }
.book-library h2 small { margin-left: 5px; font-weight: 400; }
.book-search { display: flex; position: relative; align-items: center; flex: 0 1 280px; }
.book-search svg { position: absolute; left: 10px; color: var(--ink-soft); pointer-events: none; }
.book-search input { color: inherit; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); padding: 8px 10px 8px 33px; width: 100%; min-width: 0; font: inherit; }
:where(a, input):focus-visible { outline: 2px solid var(--primary); outline-offset: 2px; }
.book-list { list-style: none; padding: 0; margin: 12px 0 0; }
.book-list li { border-top: 1px solid var(--line); }
.book-row { display: flex; align-items: center; gap: 12px; padding: 12px 8px; border-radius: 8px; color: var(--ink); text-decoration: none; }
.book-row:hover { background: var(--surface-soft); }
.book-row-text { display: grid; gap: 4px; flex: 1; min-width: 0; overflow-wrap: anywhere; }
.book-icon, .book-chevron { flex: none; color: var(--ink-soft); }
.book-icon { color: var(--primary); }
.empty-library { display: grid; justify-items: center; text-align: center; padding: 40px 14px; gap: 12px; }
.empty-library > svg { color: var(--primary); }
.empty-library p { margin: 0; color: var(--ink-soft); }
</style>
