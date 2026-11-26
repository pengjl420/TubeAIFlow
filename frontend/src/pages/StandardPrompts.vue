<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { listStandardPrompts, updateStandardPrompt, type StandardPrompt } from '../api/standardPrompts'
import { showToast, usePageFeedback } from '../services/feedback'

const prompts = ref<StandardPrompt[]>([])
const drafts = ref<Record<string, string>>({})
const saving = ref('')
const loading = ref(false)
const error = ref('')
usePageFeedback(error, undefined, { errorTitle: '标准提示词操作失败' })

async function loadPrompts() {
  loading.value = true
  error.value = ''
  try {
    prompts.value = await listStandardPrompts()
    drafts.value = Object.fromEntries(prompts.value.map(prompt => [prompt.key, prompt.content]))
  } catch (err) {
    error.value = err instanceof Error ? err.message : '加载标准提示词失败'
  } finally {
    loading.value = false
  }
}

async function savePrompt(prompt: StandardPrompt) {
  saving.value = prompt.key
  error.value = ''
  try {
    const updated = await updateStandardPrompt(prompt.key, drafts.value[prompt.key])
    prompts.value = prompts.value.map(item => item.key === updated.key ? updated : item)
    showToast({ title: '标准提示词已保存', tone: 'success' })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '保存标准提示词失败'
  } finally {
    saving.value = ''
  }
}

onMounted(loadPrompts)
</script>

<template>
  <section>
    <header class="taf-page-heading taf-sticky-heading">
      <h1>标准提示词</h1>
    </header>
    <p v-if="loading" role="status">正在加载提示词…</p>
    <button v-else-if="error && !prompts.length" type="button" @click="loadPrompts">重新加载</button>
    <form v-for="prompt in prompts" :key="prompt.key" class="prompt-form" @submit.prevent="savePrompt(prompt)">
      <label :for="prompt.key">{{ prompt.title }}</label>
      <textarea :id="prompt.key" v-model="drafts[prompt.key]" rows="10" maxlength="20000" :disabled="saving === prompt.key" />
      <div class="prompt-actions">
        <button class="primary-button" type="submit" :disabled="!!saving || !drafts[prompt.key]?.trim() || drafts[prompt.key] === prompt.content">
          {{ saving === prompt.key ? '正在保存…' : '保存提示词' }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.prompt-form {
  background: #fff;
  border: 1px solid #e1e7ef;
  border-radius: 13px;
  display: grid;
  gap: 12px;
  max-width: 820px;
  padding: 20px;
}
.prompt-form label { font-weight: 700; }
.prompt-form textarea {
  border: 1px solid #dce3ec;
  border-radius: 8px;
  font: inherit;
  line-height: 1.7;
  padding: 12px;
  resize: vertical;
  width: 100%;
}
.prompt-actions { display: flex; justify-content: flex-end; }
</style>
