<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'
import { Trash2, X } from 'lucide-vue-next'

const props = defineProps<{
  selectedCount: number
  totalSelectableCount: number
  deleting?: boolean
  deleteLabel?: string
}>()

const emit = defineEmits<{
  selectAll: []
  clear: []
  delete: []
}>()

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || props.selectedCount <= 0 || props.deleting) return
  if (document.querySelector('dialog[open]')) return
  const active = document.activeElement
  if (
    active instanceof HTMLTextAreaElement ||
    active instanceof HTMLSelectElement ||
    (active instanceof HTMLInputElement && active.type !== 'checkbox')
  ) {
    return
  }
  event.preventDefault()
  emit('clear')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Transition name="taf-batch-dock">
    <div v-if="selectedCount > 0" class="taf-batch-dock-wrap">
      <div class="taf-batch-bar" role="region" aria-label="批量操作">
        <div class="taf-batch-left">
          <span class="taf-batch-count">已选 <strong>{{ selectedCount }}</strong> 项</span>
          <button
            v-if="totalSelectableCount > selectedCount"
            type="button"
            class="taf-batch-link"
            :disabled="deleting"
            @click="emit('selectAll')"
          >
            全选当前全部 {{ totalSelectableCount }} 项
          </button>
          <button
            type="button"
            class="taf-batch-link"
            title="取消选择 (Esc)"
            :disabled="deleting"
            @click="emit('clear')"
          >
            取消选择
          </button>
        </div>
        <div class="taf-batch-right">
          <button
            type="button"
            class="taf-batch-delete"
            :disabled="deleting"
            @click="emit('delete')"
          >
            <Trash2 :size="15" aria-hidden="true" />
            <span>{{ deleting ? '正在删除…' : `${deleteLabel || '批量删除'} (${selectedCount})` }}</span>
          </button>
          <button
            type="button"
            class="taf-batch-close"
            aria-label="取消选择"
            title="取消选择 (Esc)"
            :disabled="deleting"
            @click="emit('clear')"
          >
            <X :size="15" aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>
  </Transition>
</template>

<style scoped>
.taf-batch-dock-wrap {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 42px;
  z-index: 6;
  display: flex;
  justify-content: center;
  padding: 0 12px;
  pointer-events: none;
}

.taf-batch-bar {
  pointer-events: auto;
  display: inline-flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
  max-width: 100%;
  padding: 6px 8px 6px 14px;
  border: 1px solid #b8d0ff;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  box-shadow:
    0 12px 28px rgba(15, 23, 42, 0.14),
    0 2px 8px rgba(7, 91, 245, 0.1);
  font-size: 12.5px;
  user-select: none;
}

.taf-batch-left,
.taf-batch-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.taf-batch-count {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--ink);
  white-space: nowrap;
}

.taf-batch-count strong {
  color: var(--primary);
  font-variant-numeric: tabular-nums;
}

.taf-batch-link {
  min-height: 28px;
  padding: 2px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #1558bb;
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}

.taf-batch-link:hover:enabled {
  background: var(--primary-soft);
}

.taf-batch-delete {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 4px 12px;
  border: 1px solid #e6a9b2;
  border-radius: 9px;
  background: #fff5f6;
  color: #b42335;
  font-size: 13px;
  font-weight: 650;
  white-space: nowrap;
  cursor: pointer;
}

.taf-batch-delete:hover:enabled {
  background: #ffe4e8;
  border-color: #d74855;
}

.taf-batch-close {
  display: inline-grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-soft);
  cursor: pointer;
}

.taf-batch-close:hover:enabled {
  background: var(--surface-soft);
  color: var(--ink);
}

.taf-batch-delete:disabled,
.taf-batch-link:disabled,
.taf-batch-close:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.taf-batch-dock-enter-active,
.taf-batch-dock-leave-active {
  transition: opacity 0.16s ease, transform 0.16s ease;
}

.taf-batch-dock-enter-from,
.taf-batch-dock-leave-to {
  opacity: 0;
  transform: translateY(10px);
}

@media (max-width: 760px) {
  .taf-batch-dock-wrap {
    bottom: 64px;
  }
  .taf-batch-bar {
    padding: 8px 10px 8px 12px;
    gap: 6px 10px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .taf-batch-dock-enter-active,
  .taf-batch-dock-leave-active {
    transition: none;
  }
}
</style>
