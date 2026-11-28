<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave } from 'vue-router'
import { listStandardPrompts, updateStandardPrompt, type StandardPrompt } from '../api/standardPrompts'
import { confirmAction, showToast, usePageFeedback } from '../services/feedback'

const prompts = ref<StandardPrompt[]>([])
const drafts = ref<Record<string, string>>({})
const saving = ref('')
const loading = ref(false)
const error = ref('')
const dirty = computed(() => prompts.value.some(prompt => drafts.value[prompt.key] !== prompt.content))

function beforeUnload(event: BeforeUnloadEvent) {
  if (!dirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

onBeforeRouteLeave(() => !dirty.value || confirmAction({
  title: '有未保存的提示词',
  description: '离开页面会丢弃尚未保存的修改。',
  confirmText: '放弃修改并离开',
  tone: 'warning',
}))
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
  const content = drafts.value[prompt.key]
  if (saving.value || !content?.trim() || content === prompt.content) return
  saving.value = prompt.key
  error.value = ''
  try {
    const updated = await updateStandardPrompt(prompt.key, content)
    drafts.value[prompt.key] = updated.content
    prompts.value = prompts.value.map(item => item.key === updated.key ? updated : item)
    showToast({ title: '标准提示词已保存', tone: 'success' })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '保存标准提示词失败'
  } finally {
    saving.value = ''
  }
}

onMounted(() => {
  window.addEventListener('beforeunload', beforeUnload)
  void loadPrompts()
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
</script>

<template>
  <section>
    <header class="taf-page-heading taf-view-heading">
      <div><h1>标准提示词</h1><p>管理配音工作流中可复制使用的提示词。</p></div>
    </header>
    <div v-if="loading || !prompts.length" class="taf-state">
      <p v-if="loading" role="status">正在加载提示词…</p>
      <template v-else-if="error"><p role="alert">{{ error }}</p><button type="button" @click="loadPrompts">重新加载</button></template>
      <p v-else role="status">暂无标准提示词。</p>
    </div>
    <p v-else-if="error" class="taf-state" role="alert">{{ error }}</p>
    <form v-for="prompt in prompts" :key="prompt.key" class="prompt-form" @submit.prevent="savePrompt(prompt)">
      <label :for="prompt.key">{{ prompt.title }}</label>
      <textarea :id="prompt.key" v-model="drafts[prompt.key]" rows="10" maxlength="20000" :disabled="saving === prompt.key" />
      <div class="prompt-actions">
        <small>{{ drafts[prompt.key] === prompt.content ? '已保存' : '有未保存的修改' }} · {{ drafts[prompt.key]?.length || 0 }} / 20000</small>
        <button class="primary-button" type="submit" :disabled="!!saving || !drafts[prompt.key]?.trim() || drafts[prompt.key] === prompt.content">
          {{ saving === prompt.key ? '正在保存…' : '保存提示词' }}
        </button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.prompt-form {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  margin-bottom: 16px;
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
.prompt-actions { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
.prompt-actions small { color: var(--ink-soft); }
</style>
