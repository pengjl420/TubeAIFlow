<script setup lang="ts" generic="Status extends string">
import { nextTick, ref } from 'vue'

const { labels, panelId } = defineProps<{
  labels: Record<Status, string>
  pending?: boolean
  counts: Record<Status, number>
  label: string
  panelId: string
}>()
const selected = defineModel<Status>({ required: true })
const tabList = ref<HTMLElement>()
const statusIds = Object.keys(labels) as Status[]

async function onTabKey(event: KeyboardEvent, index: number) {
  const last = statusIds.length - 1
  const positions: Record<string, number> = {
    ArrowLeft: index === 0 ? last : index - 1,
    ArrowRight: index === last ? 0 : index + 1,
    Home: 0,
    End: last,
  }
  const target = positions[event.key]
  if (target === undefined) return
  event.preventDefault()
  selected.value = statusIds[target]
  await nextTick()
  tabList.value?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[target]?.focus()
}
</script>

<template>
  <div ref="tabList" class="taf-list-tabs" role="tablist" :aria-label="label">
    <button v-for="(status, index) in statusIds" :id="`${panelId}-status-${status}`" :key="status"
      type="button" role="tab" :aria-controls="panelId" :aria-selected="status === selected"
      :tabindex="status === selected ? 0 : -1" @click="selected = status" @keydown="onTabKey($event, index)">
      {{ labels[status] }} <span>{{ pending ? '—' : counts[status] }}</span>
    </button>
  </div>
</template>
