<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ArrowDown, ArrowUp } from 'lucide-vue-next'
import { ApiError } from '../../api/client'
import { listMediaBatchQueue, saveMediaBatchQueue, type MediaBatchQueue } from '../../api/shotBooks'
import { isDrawerBackdropClick } from '../../utils/dialog'
import { productionReleaseTone } from '../../utils/releaseDate'

defineProps<{ releaseCalendar: Date }>()
const emit = defineEmits<{ close: []; saved: []; refresh: [] }>()

const dialog = ref<HTMLDialogElement>()
const queue = ref<MediaBatchQueue>()
const draft = ref<MediaBatchQueue['items']>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const dirty = computed(() => draft.value.some((item, index) => item.id !== queue.value?.items[index]?.id))

async function loadQueue(message = '') {
  loading.value = true
  error.value = message
  queue.value = undefined
  draft.value = []
  try {
    queue.value = await listMediaBatchQueue()
    draft.value = [...queue.value.items]
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

function move(index: number, direction: -1 | 1) {
  const next = index + direction
  if (saving.value || next < 0 || next >= draft.value.length) return
  const item = draft.value[index]
  draft.value[index] = draft.value[next]
  draft.value[next] = item
  error.value = ''
}

function close() {
  if (!saving.value) dialog.value?.close()
}

async function save() {
  if (saving.value || !queue.value || !dirty.value) return
  saving.value = true
  error.value = ''
  try {
    await saveMediaBatchQueue(draft.value.map(item => item.id), queue.value.queue_version)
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
    @cancel.prevent="close" @click.self="isDrawerBackdropClick($event) && close()" @close="emit('close')">
    <form @submit.prevent="save">
      <h2 id="shot-queue-title">调整位次</h2>
      <p v-if="loading" role="status">正在读取队列…</p>
      <p v-if="error" class="queue-error" role="alert">{{ error }}</p>
      <button v-if="!loading && !queue" type="button" @click="loadQueue()">重新读取队列</button>
      <template v-if="queue">
        <fieldset v-if="draft.length" class="queue-picker" aria-label="调整排队顺序" :disabled="saving">
          <ol class="queue-list" aria-label="当前排队顺序">
            <li v-for="(item, index) in draft" :key="item.id">
              <div class="queue-row">
                <div class="queue-item">
                  <strong>{{ item.title }}</strong>
                  <span v-if="item.release_date" class="taf-release-tag"
                    :data-tone="productionReleaseTone(item.release_date, releaseCalendar)">{{ item.release_date }}</span>
                </div>
                <div class="queue-controls queue-move">
                  <button type="button" :disabled="index === 0" :aria-label="`上移：${item.title}`" title="上移"
                    @click="move(index, -1)"><ArrowUp :size="16" aria-hidden="true" /></button>
                  <button type="button" :disabled="index === draft.length - 1" :aria-label="`下移：${item.title}`" title="下移"
                    @click="move(index, 1)"><ArrowDown :size="16" aria-hidden="true" /></button>
                </div>
              </div>
            </li>
          </ol>
        </fieldset>
        <p v-else role="status">暂无待启动批次。</p>
      </template>
      <footer class="queue-controls queue-footer">
        <button type="button" autofocus :disabled="saving" @click="close">{{ queue && !draft.length ? '关闭' : '取消' }}</button>
        <button v-if="draft.length" class="queue-save" type="submit" :disabled="saving || !dirty">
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
.queue-list { max-height: min(36vh, 300px); overflow: auto; margin: 0; padding-inline-start: 36px; border: 1px solid var(--line); border-radius: 8px; }
.queue-list li { overflow-wrap: anywhere; }
.queue-list li + li { border-top: 1px solid var(--line); }
.queue-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 8px; }
.queue-item { display: grid; justify-items: start; gap: 2px; min-width: 0; }
.queue-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.queue-dialog button { min-height: 36px; padding: 6px 11px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); color: inherit; }
.queue-dialog .queue-move { flex: none; gap: 4px; }
.queue-dialog .queue-move button { display: grid; width: 36px; padding: 0; place-items: center; }
.queue-dialog button:disabled { opacity: .55; }
.queue-dialog .queue-save { background: var(--primary); border-color: var(--primary); color: #fff; font-weight: 650; }
.queue-footer { justify-content: flex-end; }
.queue-error { color: #a42335; }
</style>
