<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ApiError } from '../../api/client'
import { listMediaBatchQueue, moveMediaBatch, type MediaBatchQueue } from '../../api/shotBooks'

const emit = defineEmits<{ close: []; saved: []; refresh: [] }>()

const dialog = ref<HTMLDialogElement>()
const queue = ref<MediaBatchQueue>()
const selectedBatchId = ref('')
const target = ref<number | string>('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const current = computed(() => queue.value?.items.find(item => item.id === selectedBatchId.value))
const total = computed(() => queue.value?.items.length ?? 0)
const targetPosition = computed(() => {
  const value = target.value
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= total.value ? value : null
})

async function loadQueue(message = '') {
  loading.value = true
  error.value = message
  queue.value = undefined
  target.value = ''
  try {
    queue.value = await listMediaBatchQueue()
    if (!current.value) selectedBatchId.value = ''
    target.value = current.value?.queue_position ?? ''
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

function selectBatch(id: string, position: number) {
  selectedBatchId.value = id
  target.value = position
  error.value = ''
}

function close() {
  if (!saving.value) dialog.value?.close()
}

async function save() {
  const position = targetPosition.value
  const batch = current.value
  if (saving.value || !queue.value || !batch || position === null || position === batch.queue_position) return
  saving.value = true
  error.value = ''
  try {
    await moveMediaBatch(batch.book_id, batch.id, position, queue.value.queue_version)
  } catch (reason) {
    const message = (reason as Error).message
    if (reason instanceof ApiError && (reason.status === 409 || reason.status === 404)) {
      emit('refresh')
      await loadQueue(message)
    } else {
      error.value = message
    }
    return
  } finally {
    saving.value = false
  }
  emit('saved')
  close()
}

onMounted(() => {
  dialog.value?.showModal()
  void loadQueue()
})
</script>

<template>
  <dialog ref="dialog" class="queue-dialog" aria-labelledby="shot-queue-title"
    @cancel.prevent="close" @close="emit('close')">
    <form @submit.prevent="save">
      <h2 id="shot-queue-title">调整位次</h2>
      <p v-if="loading" role="status">正在读取队列…</p>
      <p v-if="error" class="queue-error" role="alert">{{ error }}</p>
      <button v-if="!loading && !queue" type="button" @click="loadQueue()">重新读取队列</button>
      <template v-if="queue">
        <fieldset v-if="total" class="queue-picker" :disabled="saving">
          <legend>选择要调整的批次</legend>
          <ol class="queue-list" aria-label="当前排队顺序">
            <li v-for="item in queue.items" :key="item.id" :class="{ selected: item.id === selectedBatchId }">
              <label class="queue-option">
                <input type="radio" name="shot-queue-batch" :checked="item.id === selectedBatchId"
                  @change="selectBatch(item.id, item.queue_position)" />
                <span>
                  <strong>{{ item.title }}</strong>
                  <small class="queue-item-meta">
                    <span :class="{ 'taf-release-tag': item.release_date }">发布日期 {{ item.release_date || '未设置' }}</span>
                    <span>创建于 {{ new Date(item.created_at * 1000).toLocaleString('zh-CN') }}</span>
                    <span v-if="item.paused">已暂停</span>
                  </small>
                </span>
              </label>
            </li>
          </ol>
        </fieldset>
        <p v-else role="status">暂无待启动批次。</p>
        <template v-if="current">
          <div class="queue-controls">
            <label for="shot-queue-position">目标位次</label>
            <input id="shot-queue-position" v-model.number="target" type="number" min="1" :max="total" step="1"
              required :disabled="saving" />
            <span>共 {{ total }} 位</span>
          </div>
          <div class="queue-controls">
            <button type="button" :disabled="saving || targetPosition === 1" @click="target = 1">置顶</button>
            <button type="button" :disabled="saving || targetPosition === null || targetPosition <= 1"
              @click="target = Number(target) - 1">上移</button>
            <button type="button" :disabled="saving || targetPosition === null || targetPosition >= total"
              @click="target = Number(target) + 1">下移</button>
          </div>
        </template>
      </template>
      <footer class="queue-controls queue-footer">
        <button type="button" autofocus :disabled="saving" @click="close">{{ queue && total === 0 ? '关闭' : '取消' }}</button>
        <button v-if="current" class="queue-save" type="submit"
          :disabled="saving || targetPosition === null || targetPosition === current.queue_position">
          {{ saving ? '正在保存…' : '保存位次' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.queue-dialog { width: min(520px, calc(100% - 32px)); box-sizing: border-box; padding: 24px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); color: var(--ink); }
.queue-dialog::backdrop { background: #19253745; }
form { display: grid; gap: 12px; }
h2 { margin: 0; font-size: 20px; }
p { margin: 0; }
.queue-picker { min-width: 0; margin: 0; padding: 0; border: 0; }
.queue-picker legend { margin-bottom: 8px; padding: 0; }
.queue-list { max-height: min(36vh, 300px); overflow: auto; margin: 0; padding-inline-start: 36px; border: 1px solid var(--line); border-radius: 8px; }
.queue-list li { overflow-wrap: anywhere; }
.queue-list li.selected { background: var(--primary-soft); }
.queue-option { display: flex; align-items: flex-start; gap: 8px; padding: 8px; cursor: pointer; }
.queue-option input { flex: none; margin: 3px 0 0; accent-color: var(--primary); }
.queue-option > span { min-width: 0; }
.queue-item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; color: var(--ink-soft); }
.queue-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.queue-controls input { width: 6em; }
.queue-dialog button { min-height: 36px; padding: 6px 11px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: inherit; }
.queue-dialog button:disabled { opacity: .55; }
.queue-dialog .queue-save { background: var(--primary); border-color: var(--primary); color: #fff; font-weight: 650; }
.queue-footer { justify-content: flex-end; }
.queue-error { color: #a42335; }
</style>
