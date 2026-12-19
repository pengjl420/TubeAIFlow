<script setup lang="ts">
import { Trash2 } from 'lucide-vue-next'

defineProps<{
  selectedCount: number
  pageSelectableCount: number
  totalSelectableCount: number
  allPageSelected: boolean
  somePageSelected: boolean
  deleting?: boolean
  showSelectAll?: boolean
  deleteLabel?: string
}>()

defineEmits<{
  togglePage: [checked: boolean]
  selectAll: []
  clear: []
  delete: []
}>()
</script>

<template>
  <div v-if="selectedCount > 0 || (showSelectAll && pageSelectableCount > 0)"
    class="taf-batch-bar" :class="{ active: selectedCount > 0 }" role="region" aria-label="批量操作">
    <div class="taf-batch-left">
      <label v-if="showSelectAll" class="taf-batch-select-all">
        <input type="checkbox" :checked="allPageSelected" :indeterminate="somePageSelected"
          :disabled="deleting || !pageSelectableCount"
          @change="$emit('togglePage', ($event.target as HTMLInputElement).checked)" />
        <span>全选本页</span>
      </label>
      <template v-if="selectedCount > 0">
        <span class="taf-batch-count">已选 <strong>{{ selectedCount }}</strong> 项</span>
        <button v-if="totalSelectableCount > selectedCount" type="button" class="taf-batch-link"
          :disabled="deleting" @click="$emit('selectAll')">
          全选当前全部 {{ totalSelectableCount }} 项
        </button>
        <button type="button" class="taf-batch-link" :disabled="deleting" @click="$emit('clear')">
          取消选择
        </button>
      </template>
    </div>
    <div v-if="selectedCount > 0" class="taf-batch-right">
      <button type="button" class="taf-batch-delete" :disabled="deleting" @click="$emit('delete')">
        <Trash2 :size="15" aria-hidden="true" />
        <span>{{ deleting ? '正在删除…' : `${deleteLabel || '批量删除'} (${selectedCount})` }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.taf-batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 14px;
  margin-bottom: 10px;
  padding: 7px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius-md);
  background: var(--surface);
  font-size: 13px;
}
.taf-batch-bar.active {
  border-color: #b8d0ff;
  background: var(--primary-soft);
}
.taf-batch-left,
.taf-batch-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
}
.taf-batch-select-all {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--ink);
  font-weight: 600;
  cursor: pointer;
  user-select: none;
}
.taf-batch-select-all input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--primary);
  cursor: pointer;
}
.taf-batch-count {
  color: var(--ink);
}
.taf-batch-count strong {
  color: var(--primary);
  font-variant-numeric: tabular-nums;
}
.taf-batch-link {
  min-height: 28px;
  padding: 2px 4px;
  border: 0;
  background: transparent;
  color: #1558bb;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.taf-batch-link:hover:enabled {
  text-decoration: underline;
}
.taf-batch-delete {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 4px 12px;
  border: 1px solid #e6a9b2;
  border-radius: 8px;
  background: #fff5f6;
  color: #b42335;
  font-size: 13px;
  font-weight: 650;
  cursor: pointer;
}
.taf-batch-delete:hover:enabled {
  background: #ffe4e8;
  border-color: #d74855;
}
.taf-batch-delete:disabled,
.taf-batch-link:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
