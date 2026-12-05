<script setup lang="ts">
import { ref } from 'vue'
import { Search, X } from 'lucide-vue-next'

defineProps<{ label: string; placeholder: string }>()
const model = defineModel<string>({ required: true })
const input = ref<HTMLInputElement>()

function focus() {
  input.value?.focus()
}

function clear() {
  model.value = ''
  focus()
}

function onEscape(event: KeyboardEvent) {
  if (event.isComposing || !model.value) return
  event.preventDefault()
  event.stopPropagation()
  clear()
}

defineExpose({ focus })
</script>

<template>
  <div class="taf-search">
    <Search :size="16" aria-hidden="true" />
    <input ref="input" v-model="model" type="search" :aria-label="label" :placeholder="placeholder"
      @keydown.esc="onEscape" />
    <button v-if="model" type="button" aria-label="清空搜索" title="清空搜索" @click="clear">
      <X :size="16" aria-hidden="true" />
    </button>
  </div>
</template>
