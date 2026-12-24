<script setup lang="ts">
import { ref, useId } from 'vue'
import ReleaseDateInput from './ReleaseDateInput.vue'
import { isDrawerBackdropClick } from '../../utils/dialog'

const props = defineProps<{ save: (id: string, date: string | null) => Promise<void> }>()
const dialog = ref<HTMLDialogElement>()
const titleId = useId()
const inputId = useId()
const recordId = ref('')
const recordName = ref('')
const originalDate = ref<string | null>(null)
const date = ref<string | null>(null)
const saving = ref(false)
const error = ref('')

function open(id: string, name: string, value?: string | null) {
  recordId.value = id
  recordName.value = name
  originalDate.value = date.value = value ?? null
  error.value = ''
  dialog.value?.showModal()
}

function close() {
  if (!saving.value) dialog.value?.close()
}

async function save(value: string | null) {
  if (saving.value || value === originalDate.value) return
  saving.value = true
  error.value = ''
  try {
    await props.save(recordId.value, value)
    dialog.value?.close()
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '发布日期保存失败，请重试。'
  } finally {
    saving.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="release-date-dialog" :aria-labelledby="titleId"
    @cancel.prevent="close" @click.self="isDrawerBackdropClick($event) && close()">
    <form @submit.prevent="save(date)">
      <h2 :id="titleId">设置发布日期</h2>
      <p>{{ recordName }}</p>
      <label :for="inputId">发布日期</label>
      <ReleaseDateInput :id="inputId" v-model="date" autofocus :disabled="saving" />
      <p v-if="error" role="alert" class="save-error">{{ error }}</p>
      <div class="date-actions">
        <button v-if="originalDate" class="secondary-button clear-date" type="button" :disabled="saving" @click="save(null)">清除日期</button>
        <button class="secondary-button" type="button" :disabled="saving" @click="close">取消</button>
        <button class="primary-button" type="submit" :disabled="saving || date === originalDate">{{ saving ? '保存中…' : '保存' }}</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.release-date-dialog {
  width: min(420px, calc(100% - 32px));
  box-sizing: border-box;
  padding: 24px;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--surface);
  color: var(--ink);
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.22);
}
.release-date-dialog[open] { animation: release-dialog-in .16s cubic-bezier(0.16, 1, 0.3, 1); }
@keyframes release-dialog-in {
  from { opacity: 0; transform: translateY(8px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
.release-date-dialog::backdrop {
  background: rgba(15, 23, 42, 0.4);
  backdrop-filter: blur(3px);
  -webkit-backdrop-filter: blur(3px);
}
form { display: grid; gap: 12px; }
h2 { margin: 0; font-size: 19px; letter-spacing: -.015em; }
p { margin: 0; color: var(--ink-soft); font-size: 13px; overflow-wrap: anywhere; }
label { font-size: 13px; font-weight: 600; color: var(--ink); }
.save-error { color: #a61f38; font-size: 13px; }
.date-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 6px; padding-top: 12px; border-top: 1px solid var(--line); }
.clear-date { margin-right: auto; }
@media (prefers-reduced-motion: reduce) {
  .release-date-dialog[open] { animation: none; }
}
</style>
