<script setup lang="ts">
import { ChevronRight, FileSpreadsheet } from 'lucide-vue-next'
import type { ShotBook } from '../../api/shotBooks'
import { productionReleaseTone } from '../../utils/releaseDate'
import { batchStatus } from '../../workflows/useShotMediaBatches'

defineProps<{ books: ShotBook[]; hasBooks: boolean; loading: boolean; hasError: boolean; refreshFailed: boolean; releaseCalendar: Date }>()
</script>

<template>
  <section v-if="!loading && !hasError && !hasBooks" class="panel empty-library">
    <FileSpreadsheet :size="32" />
    <h2>还没有分镜文档</h2>
    <p>导入 Excel 工作簿后，即可逐镜编辑提示词和生成素材。</p>
  </section>

  <section v-if="hasBooks" class="panel book-library" aria-labelledby="book-library-title">
    <div v-if="books.length" class="book-columns" aria-hidden="true">
      <span>文档名称</span><span>发布日期 ↓</span><span>字幕来源</span><span>画幅</span><span>生成状态</span><span>操作</span>
    </div>
    <p v-if="refreshFailed" class="refresh-notice" role="status">生成状态暂时无法更新，正在自动重试。</p>
    <ul v-if="books.length" class="book-list">
      <li v-for="item in books" :key="item.id">
        <RouterLink class="book-row" :to="{ path: '/shot-books', query: { book: item.id } }">
          <span class="book-name">
            <span class="book-icon"><FileSpreadsheet :size="20" aria-hidden="true" /></span>
            <span class="book-row-text">
              <strong :title="item.project_title">{{ item.project_title }}</strong>
              <small>{{ item.workbook_name }}</small>
            </span>
          </span>
          <span class="book-release" title="发布日期">
            <span v-if="item.release_date" class="taf-release-tag"
              :data-tone="productionReleaseTone(item.release_date, releaseCalendar)">{{ item.release_date }}</span>
            <small v-else>—</small>
          </span>
          <small class="book-source">{{ item.source_name || '—' }}</small>
          <span class="book-ratio"><small>{{ item.aspect_ratio || '—' }}</small></span>
          <span class="book-status">
            <small class="mobile-status-label">生成状态</small>
            <small v-if="!item.queued_batches?.length || item.batch_status?.status !== 'queued'" class="status-badge" :class="{
              success: !item.batch_status?.paused && item.batch_status?.status === 'succeeded',
              warning: item.batch_status?.paused || ['failed', 'merge_failed'].includes(item.batch_status?.status || ''),
              active: item.batch_status && !item.batch_status.paused && ['queued', 'images', 'videos', 'merge_pending', 'merging'].includes(item.batch_status.status),
            }">{{ item.batch_status ? batchStatus(item.batch_status) : '暂无批次' }}</small>
            <small v-for="batch in item.queued_batches" :key="batch.id" class="status-badge"
              :class="batch.paused ? 'warning' : 'active'">
              {{ batchStatus({ status: 'queued', paused: batch.paused, queue_position: batch.queue_position }) }}
            </small>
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
.panel { min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: 12px; }
.book-library { container-type: inline-size; padding: 0; }
.empty { padding: 10px 18px; color: var(--ink-soft); }
.book-list { list-style: none; padding: 0; margin: 0; }
.book-list li { border-top: 1px solid var(--line); }
.book-row, .book-columns { display: grid; grid-template-columns: minmax(0, 2fr) 88px minmax(0, 1fr) minmax(44px, .5fr) minmax(84px, .7fr) 96px; align-items: center; gap: 14px; padding: 13px 18px; }
.book-columns { position: sticky; top: 0; z-index: 1; border-radius: 11px 11px 0 0; font-size: 13px; font-weight: 600; background: var(--surface-soft); color: var(--ink-soft); }
.book-row { color: var(--ink); text-decoration: none; }
.book-row:focus-visible { outline: 2px solid var(--primary); outline-offset: -2px; }
.book-list li:last-child .book-row { border-radius: 0 0 12px 12px; }
.book-row:hover { background: var(--primary-soft); }
.book-name, .book-action { display: flex; align-items: center; gap: 10px; min-width: 0; }
.book-row-text { display: grid; gap: 4px; min-width: 0; overflow-wrap: anywhere; }
.book-icon { display: grid; place-items: center; width: 39px; height: 39px; flex: none; color: var(--primary); background: var(--primary-soft); border-radius: 8px; }
.book-source { overflow-wrap: anywhere; }
.book-ratio small { display: inline-block; padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.book-status { display: grid; justify-items: start; gap: 6px; }
.mobile-status-label { display: none; }
.status-badge { padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.status-badge.active { color: var(--primary); background: var(--primary-soft); }
.status-badge.success { color: #17684f; background: #e8f5ee; }
.status-badge.warning { color: #89500a; background: #fff2db; }
.refresh-notice { margin: 0; padding: 10px 18px; color: var(--ink-soft); font-size: 13px; }
.book-action { color: var(--primary); font-size: 13px; font-weight: 650; white-space: nowrap; }
@container (max-width: 620px) {
  .book-columns { display: none; }
  .book-row { grid-template-columns: minmax(0, 1fr) auto auto; gap: 5px 10px; }
  .book-name { grid-column: 1 / -1; }
  .book-source { padding-left: 49px; }
  .book-status { grid-column: 1 / 3; grid-row: 2; padding-left: 49px; }
  .book-release { grid-column: 3; grid-row: 2; justify-self: end; }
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
