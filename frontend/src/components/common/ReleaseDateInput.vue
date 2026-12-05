<script setup lang="ts">
import { computed } from 'vue'

const tag = defineModel<string | null>({ required: true })
const date = computed({
  get: () => tag.value ? `${tag.value.slice(0, 4)}-${tag.value.slice(4, 6)}-${tag.value.slice(6, 8)}` : '',
  set: value => { tag.value = value.replace(/-/g, '') || null },
})
</script>

<template>
  <input v-model="date" type="date" min="0001-01-01" max="9999-12-31" />
</template>
