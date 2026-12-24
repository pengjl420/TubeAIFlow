<script setup lang="ts">
import { ref, useId, watch } from 'vue'
import { ChevronLeft, ChevronRight } from 'lucide-vue-next'

const { total, pages } = defineProps<{ total: number; pages: number }>()
const page = defineModel<number>('page', { required: true })
const pageSize = defineModel<number>('pageSize', { required: true })
const jumpId = useId()
const targetPage = ref(String(page.value))

watch([page, pages], () => { targetPage.value = String(page.value) })

function jump() {
  const target = Number(targetPage.value)
  const destination = /^[0-9]+$/.test(targetPage.value.trim()) && Number.isSafeInteger(target)
    ? Math.max(1, Math.min(target, pages))
    : page.value
  page.value = destination
  targetPage.value = String(destination)
}
</script>

<template>
  <nav class="list-pagination" aria-label="列表分页">
    <div v-if="$slots.leading" class="list-pagination-leading">
      <slot name="leading" />
    </div>
    <div class="list-pagination-controls">
      <span>共 {{ total }} 条</span>
      <select v-model="pageSize" aria-label="每页显示条数">
        <option :value="10">10 条/页</option>
        <option :value="20">20 条/页</option>
        <option :value="50">50 条/页</option>
      </select>
      <div class="page-controls">
        <button type="button" aria-label="上一页" title="上一页" :disabled="page <= 1" @click="page--">
          <ChevronLeft :size="16" aria-hidden="true" />
        </button>
        <span role="status">第 {{ page }} / {{ pages }} 页</span>
        <button type="button" aria-label="下一页" title="下一页" :disabled="page >= pages" @click="page++">
          <ChevronRight :size="16" aria-hidden="true" />
        </button>
      </div>
      <form class="page-controls" @submit.prevent="jump">
        <label :for="jumpId">跳至</label>
        <input :id="jumpId" v-model="targetPage" type="text" inputmode="numeric" aria-label="跳转到指定页" :disabled="pages <= 1" />
        <button type="submit" :disabled="pages <= 1">跳转</button>
      </form>
    </div>
  </nav>
</template>

<style scoped>
.list-pagination,
.list-pagination-leading,
.list-pagination-controls,
.page-controls {
  display: flex;
  align-items: center;
  gap: 8px;
}
.list-pagination {
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 8px 16px;
  border-top: 1px solid var(--line);
  padding-top: 10px;
  color: var(--ink-soft);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  user-select: none;
}
.list-pagination-leading {
  margin-inline-end: auto;
}
.list-pagination-controls {
  flex-wrap: wrap;
  justify-content: flex-end;
  margin-inline-start: auto;
}
.list-pagination-controls :is(button, input, select) {
  min-height: 34px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background-color: var(--surface);
  color: var(--ink);
  font: inherit;
  transition: border-color .14s ease, background-color .14s ease, color .14s ease;
}
.list-pagination-controls select { padding-inline-start: 10px; }
.list-pagination-controls input { width: 54px; padding: 4px 6px; text-align: center; }
.list-pagination-controls button { display: inline-grid; place-items: center; min-width: 34px; padding: 4px 9px; font-weight: 600; }
.list-pagination-controls button:hover:not(:disabled) { border-color: #9bb6e4; background-color: var(--primary-soft); color: var(--primary); }
.list-pagination-controls :disabled { opacity: .55; cursor: not-allowed; }
.list-pagination-controls :focus-visible { outline: 2px solid var(--primary); outline-offset: 1px; }
</style>
