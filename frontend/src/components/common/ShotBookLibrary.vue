<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight, FileSpreadsheet, Search } from 'lucide-vue-next'
import type { ShotBook } from '../../api/shotBooks'
import { batchStatus } from '../../workflows/useShotMediaBatches'

const props = defineProps<{ books: ShotBook[]; loading: boolean; hasError: boolean; refreshFailed: boolean }>()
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
      <h2 id="book-library-title" class="library-label">分镜文档列表</h2>
      <label class="book-search">
        <Search :size="16" aria-hidden="true" />
        <input v-model="bookQuery" type="search" aria-label="搜索分镜文档" placeholder="搜索标题、文件名或来源">
      </label>
      <small role="status">{{ bookQuery.trim() ? `匹配 ${matchingBooks.length} / ${books.length} 份文档` : `共 ${books.length} 份文档` }}</small>
    </div>
    <p v-if="refreshFailed" class="refresh-notice" role="status">生成状态暂时无法更新，正在自动重试。</p>
    <div v-if="matchingBooks.length" class="book-columns" aria-hidden="true">
      <span>文档名称</span><span>字幕来源</span><span>画幅</span><span>生成状态</span><span>操作</span>
    </div>
    <ul v-if="matchingBooks.length" class="book-list">
      <li v-for="item in matchingBooks" :key="item.id">
        <RouterLink class="book-row" :to="{ path: '/shot-books', query: { book: item.id } }">
          <span class="book-name">
            <span class="book-icon"><FileSpreadsheet :size="20" aria-hidden="true" /></span>
            <span class="book-row-text"><strong>{{ item.project_title }}</strong><small>{{ item.workbook_name }}</small></span>
          </span>
          <small class="book-source">{{ item.source_name || '—' }}</small>
          <span class="book-ratio"><small>{{ item.aspect_ratio || '—' }}</small></span>
          <span class="book-status">
            <small class="mobile-status-label">生成状态</small>
            <small class="status-badge" :class="{
              success: !item.batch_status?.paused && item.batch_status?.status === 'succeeded',
              warning: item.batch_status?.paused || ['failed', 'merge_failed'].includes(item.batch_status?.status || ''),
              active: item.batch_status && !item.batch_status.paused && ['queued', 'images', 'videos', 'merge_pending', 'merging'].includes(item.batch_status.status),
            }">{{ item.batch_status ? batchStatus(item.batch_status) : '暂无批次' }}</small>
          </span>
          <span class="book-action"><span>打开工作区</span><ChevronRight :size="16" aria-hidden="true" /></span>
        </RouterLink>
      </li>
    </ul>
    <p v-else class="empty" role="status">没有匹配的分镜文档。</p>
  </section>
</template>

<style scoped>
small { color: var(--ink-soft); }
.heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; padding: 14px 18px; }
.panel { min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; }
.book-library { container-type: inline-size; }
.library-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.empty { padding: 10px 18px; color: var(--ink-soft); }
.book-search { display: flex; position: relative; align-items: center; flex: 0 1 350px; }
.book-search svg { position: absolute; left: 10px; color: var(--ink-soft); pointer-events: none; }
.book-search input { color: inherit; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); padding: 8px 10px 8px 33px; width: 100%; min-width: 0; font: inherit; }
:where(a, input):focus-visible { outline: 2px solid var(--primary); outline-offset: -2px; }
.book-list { list-style: none; padding: 0; margin: 0; }
.book-list li { border-top: 1px solid var(--line); }
.book-row, .book-columns { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1fr) minmax(44px, .5fr) minmax(84px, .7fr) 96px; align-items: center; gap: 14px; padding: 13px 18px; }
.book-columns { font-size: 13px; font-weight: 600; background: var(--surface-soft); color: var(--ink-soft); }
.book-row { color: var(--ink); text-decoration: none; }
.book-list li:last-child .book-row { border-radius: 0 0 12px 12px; }
.book-row:hover { background: var(--primary-soft); }
.book-name, .book-action { display: flex; align-items: center; gap: 10px; min-width: 0; }
.book-row-text { display: grid; gap: 4px; min-width: 0; overflow-wrap: anywhere; }
.book-icon { display: grid; place-items: center; width: 39px; height: 39px; flex: none; color: var(--primary); background: var(--primary-soft); border-radius: 8px; }
.book-source { overflow-wrap: anywhere; }
.book-ratio small { display: inline-block; padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.book-status { display: flex; align-items: center; gap: 6px; }
.mobile-status-label { display: none; }
.status-badge { padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.status-badge.active { color: var(--primary); background: var(--primary-soft); }
.status-badge.success { color: #17684f; background: #e8f5ee; }
.status-badge.warning { color: #89500a; background: #fff2db; }
.refresh-notice { margin: 0; padding: 0 18px 10px; color: var(--ink-soft); font-size: 13px; }
.book-action { color: var(--primary); font-size: 13px; font-weight: 650; white-space: nowrap; }
@container (max-width: 620px) {
  .book-columns { display: none; }
  .book-row { grid-template-columns: minmax(0, 1fr) auto auto; gap: 5px 10px; }
  .book-name { grid-column: 1 / -1; }
  .book-source { padding-left: 49px; }
  .book-status { grid-column: 1 / -1; grid-row: 2; padding-left: 49px; }
  .mobile-status-label { display: inline; }
}
@container (max-width: 360px) {
  .book-row { padding-inline: 10px; }
  .book-action span { display: none; }
}
.empty-library { display: grid; justify-items: center; text-align: center; padding: 40px 14px; gap: 12px; }
.empty-library > svg { color: var(--primary); }
.empty-library p { margin: 0; color: var(--ink-soft); }
</style>
