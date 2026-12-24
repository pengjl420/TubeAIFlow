<script setup lang="ts">
import { ChevronRight, FileSpreadsheet, Plus } from 'lucide-vue-next'
import { ref } from 'vue'
import type { ShotBook } from '../../api/shotBooks'
import { productionReleaseTone } from '../../utils/releaseDate'
import { formatDuration } from '../../utils/time'
import { batchStatus } from '../../workflows/useShotMediaBatches'
import ReleaseDateDialog from './ReleaseDateDialog.vue'

import ListEmpty from './ListEmpty.vue'

defineEmits<{
  importBook: []
  resetFilters: []
  createBatch: [book: ShotBook]
  toggleItem: [id: string, checked: boolean]
  togglePage: [checked: boolean]
}>()
defineProps<{
  preview?: boolean
  books: ShotBook[]; hasBooks: boolean; loading: boolean; hasError: boolean; refreshFailed: boolean; releaseCalendar: Date
  saveReleaseDate: (id: string, date: string | null) => Promise<void>
  selectedIds: ReadonlySet<string>
  allPageSelected: boolean
  somePageSelected: boolean
  deleting?: boolean
  quickBatchLoadingId?: string
}>()
const releaseDateDialog = ref<InstanceType<typeof ReleaseDateDialog>>()
</script>

<template>
  <ListEmpty v-if="!loading && !hasError && !hasBooks" :icon="FileSpreadsheet"
    title="还没有分镜文档" action="选择 Excel 工作簿" @action="$emit('importBook')">
    导入 Excel 工作簿后，即可逐镜编辑提示词和生成素材。
  </ListEmpty>

  <section v-if="hasBooks" :inert="preview" class="panel book-library" aria-labelledby="book-library-title">
    <div v-if="books.length" class="book-columns">
      <label class="book-select">
        <input type="checkbox" aria-label="全选本页分镜文档" :checked="allPageSelected"
          :indeterminate="somePageSelected" :disabled="deleting || !books.length"
          @change="$emit('togglePage', ($event.target as HTMLInputElement).checked)" />
      </label>
      <span>文档名称</span><span>发布日期 ↓</span><span>配音时长</span><span>字幕来源</span><span>画幅</span><span>生成状态</span><span>操作</span>
    </div>
    <p v-if="refreshFailed" class="refresh-notice" role="status">生成状态暂时无法更新，正在自动重试。</p>
    <ul v-if="books.length" class="book-list">
      <li v-for="item in books" :key="item.id" class="book-row" :class="{ selected: selectedIds.has(item.id) }">
          <label class="book-select" @click.stop>
            <input type="checkbox" :aria-label="`选择分镜文档 ${item.project_title}`"
              :checked="selectedIds.has(item.id)" :disabled="deleting"
              @change="$emit('toggleItem', item.id, ($event.target as HTMLInputElement).checked)" />
          </label>
          <RouterLink class="book-name" :to="{ path: '/shot-books', query: { book: item.id } }">
            <span class="book-icon"><FileSpreadsheet :size="16" aria-hidden="true" /></span>
            <span class="book-row-text">
              <strong :title="item.project_title">{{ item.project_title }}</strong>
              <small>{{ item.workbook_name }}</small>
            </span>
          </RouterLink>
          <button type="button" class="book-release taf-release-tag taf-release-edit" title="设置发布日期"
            :aria-label="`${item.project_title}的发布日期${item.release_date ? ` ${item.release_date}` : '未设置'}，点击编辑`"
            :data-tone="item.release_date ? productionReleaseTone(item.release_date, releaseCalendar) : undefined"
            @click="releaseDateDialog?.open(item.id, item.project_title, item.release_date)">{{ item.release_date || '设置日期' }}</button>
          <small class="book-duration" title="配音时长">
            <span class="mobile-meta-label">配音时长 · </span>{{ formatDuration(item.voice_duration, '—') }}
          </small>
          <small class="book-source">{{ item.source_name || '—' }}</small>
          <span class="book-ratio"><small>{{ item.aspect_ratio || '—' }}</small></span>
          <span class="book-status">
            <small class="mobile-meta-label">生成状态</small>
            <button
              v-if="!item.batch_status && !item.queued_batches?.length"
              type="button"
              class="status-badge status-create"
              title="点击快速创建批次"
              :aria-label="`为 ${item.project_title} 快速创建批次`"
              aria-haspopup="dialog"
              :disabled="deleting || quickBatchLoadingId === item.id"
              @click="$emit('createBatch', item)"
            >
              <Plus :size="12" aria-hidden="true" />
              <span>{{ quickBatchLoadingId === item.id ? '加载中…' : '暂无批次' }}</span>
            </button>
            <small v-else-if="item.batch_status && (!item.queued_batches?.length || item.batch_status.status !== 'queued')" class="status-badge" :class="{
              success: !item.batch_status.paused && item.batch_status.status === 'succeeded',
              warning: item.batch_status.paused || ['failed', 'merge_failed'].includes(item.batch_status.status),
              active: !item.batch_status.paused && ['queued', 'images', 'videos', 'merge_pending', 'merging'].includes(item.batch_status.status),
            }">{{ batchStatus(item.batch_status) }}</small>
            <small v-for="batch in item.queued_batches" :key="batch.id" class="status-badge"
              :class="batch.paused ? 'warning' : 'active'">
              {{ batchStatus({ status: 'queued', paused: batch.paused, queue_position: batch.queue_position }) }}
            </small>
          </span>
          <span class="book-action" aria-hidden="true"><span>打开工作区</span><ChevronRight :size="16" /></span>
      </li>
    </ul>
    <p v-else class="empty" role="status">
      <span>没有匹配的分镜文档。</span>
      <button type="button" class="reset-filter-btn" @click="$emit('resetFilters')">清除全部筛选</button>
    </p>
  </section>
  <ReleaseDateDialog ref="releaseDateDialog" :save="saveReleaseDate" />
</template>

<style scoped>
small { color: var(--ink-soft); }
.panel { min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: var(--radius-lg); box-shadow: var(--shadow-card); }
.book-library { container-type: inline-size; padding: 0; overflow: hidden; }
.empty { display: flex; align-items: center; justify-content: center; flex-wrap: wrap; gap: 10px; margin: 0; padding: 24px 18px; color: var(--ink-soft); font-size: 14px; }
.reset-filter-btn { min-height: 32px; padding: 4px 12px; border: 1px solid var(--line-strong); border-radius: 8px; background: var(--surface); color: var(--ink); font-size: 13px; font-weight: 600; transition: border-color .14s ease, color .14s ease, background-color .14s ease; }
.reset-filter-btn:hover { border-color: var(--primary); background: var(--primary-soft); color: var(--primary); }
.book-list { list-style: none; padding: 0; margin: 0; }
.book-list li { border-top: 1px solid var(--line); }
.book-row, .book-columns { display: grid; grid-template-columns: 22px minmax(0, 2fr) 82px 58px minmax(0, 1fr) 48px minmax(78px, .7fr) 78px; align-items: center; gap: 10px; padding: 8px 12px; }
.book-columns { position: sticky; top: 0; z-index: 1; border-radius: 10px 10px 0 0; font-size: 12px; font-weight: 650; background: var(--surface-soft); color: var(--ink-soft); user-select: none; }
.book-row { position: relative; isolation: isolate; font-size: 12.5px; transition: background-color .13s ease, box-shadow .13s ease; }
.book-row:hover { background: #f6f9ff; }
.book-row.selected { background: #eaf1ff; box-shadow: inset 3px 0 0 var(--primary); }
.book-row.selected:hover { background: #e2ecff; }
.book-row:hover .book-action svg { transform: translateX(2px); }
.book-action svg { transition: transform .15s ease; }
.book-select { position: relative; z-index: 1; display: inline-flex; align-items: center; justify-content: center; cursor: pointer; }
.book-select input { width: 16px; height: 16px; margin: 0; accent-color: var(--primary); cursor: pointer; }
.book-name { color: var(--ink); text-decoration: none; }
.book-name::after { content: ''; position: absolute; inset: 0; border-radius: inherit; }
.book-name:focus-visible::after { outline: 2px solid var(--primary); outline-offset: -2px; }
.book-row:last-child, .book-row:last-child .book-name::after { border-radius: 0 0 12px 12px; }
.book-release { position: relative; z-index: 1; justify-self: start; }
.book-name, .book-action { display: flex; align-items: center; gap: 8px; min-width: 0; }
.book-row-text { display: grid; gap: 2px; min-width: 0; overflow-wrap: anywhere; }
.book-row-text small { font-size: 11px; }
.book-icon { display: grid; place-items: center; width: 30px; height: 30px; flex: none; color: var(--primary); background: var(--primary-soft); border-radius: 7px; }
.book-source { overflow-wrap: anywhere; }
.book-ratio small { display: inline-block; padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.book-status { display: grid; justify-items: start; gap: 6px; }
.book-duration { white-space: nowrap; font-variant-numeric: tabular-nums; }
.mobile-meta-label { display: none; }
.status-badge { padding: 3px 7px; border-radius: 6px; background: var(--surface-soft); }
.status-create { position: relative; z-index: 1; display: inline-flex; align-items: center; gap: 4px; min-height: 28px; padding: 2px 8px; border: 1px dashed var(--line-strong); color: var(--ink-soft); font-size: 12px; font-weight: 500; line-height: 16px; white-space: nowrap; cursor: pointer; transition: border-color .15s ease, color .15s ease, background-color .15s ease; }
.status-create:hover:not(:disabled), .status-create:focus-visible { border-color: var(--primary); border-style: solid; color: var(--primary); background: var(--primary-soft); }
.status-create:disabled { opacity: .65; cursor: wait; }
.status-badge.active { color: var(--primary); background: var(--primary-soft); }
.status-badge.success { color: #17684f; background: #e8f5ee; }
.status-badge.warning { color: #89500a; background: #fff2db; }
.refresh-notice { margin: 0; padding: 10px 18px; color: var(--ink-soft); font-size: 13px; }
.book-action { color: var(--primary); font-size: 13px; font-weight: 650; white-space: nowrap; }
@container (max-width: 620px) {
  .book-columns { display: none; }
  .book-row { grid-template-columns: 24px minmax(0, 1fr) auto auto; gap: 5px 10px; }
  .book-select { grid-column: 1; grid-row: 1; }
  .book-name { grid-column: 2 / -1; }
  .book-source { grid-column: 2 / -1; padding-left: 49px; }
  .book-status { grid-column: 2 / 4; grid-row: 2; padding-left: 49px; }
  .book-release { grid-column: 4; grid-row: 2; justify-self: end; }
  .book-duration { grid-column: 2 / -1; padding-left: 49px; }
  .mobile-meta-label { display: inline; }
}
@container (max-width: 360px) {
  .book-row { padding-inline: 10px; }
  .book-action span { display: none; }
}
</style>
