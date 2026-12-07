<script setup lang="ts">
import { ref, useId } from 'vue'
import ReleaseDateInput from './ReleaseDateInput.vue'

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
  <dialog ref="dialog" class="release-date-dialog" :aria-labelledby="titleId" @cancel.prevent="close">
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
.release-date-dialog { width: min(420px, calc(100% - 32px)); box-sizing: border-box; padding: 24px; border: 1px solid var(--line); border-radius: 12px; background: var(--surface); color: var(--ink); }
.release-date-dialog::backdrop { background: #19253745; }
form { display: grid; gap: 12px; }
h2 { margin: 0; font-size: 20px; }
p { margin: 0; color: var(--ink-soft); overflow-wrap: anywhere; }
.save-error { color: #931f2c; }
.date-actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px; }
.clear-date { margin-right: auto; }
</style>
