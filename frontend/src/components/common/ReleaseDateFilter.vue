<script setup lang="ts">
import { computed, watchEffect } from 'vue'

const value = defineModel<string>({ required: true })
const props = defineProps<{ records: { release_date?: string | null }[], minDate?: string, maxDate?: string }>()
const inRange = (date: string) => (!props.minDate || date >= props.minDate) && (!props.maxDate || date <= props.maxDate)
const dates = computed(() => [...new Set(props.records.flatMap(row => row.release_date ? [row.release_date] : []))]
  .filter(inRange).sort().reverse())
watchEffect(() => {
  if (value.value && value.value !== 'unset' && !inRange(value.value)) value.value = ''
})
</script>

<template>
  <select v-model="value" aria-label="筛选发布日期" class="taf-release-filter">
    <option value="">发布日期</option>
    <option value="unset">未设置</option>
    <option v-if="value && value !== 'unset' && inRange(value) && !dates.includes(value)" :value="value">{{ value }}</option>
    <option v-for="date in dates" :key="date" :value="date">{{ date }}</option>
  </select>
</template>
