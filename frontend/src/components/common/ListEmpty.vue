<script setup lang="ts">
import type { Component } from 'vue'

defineProps<{ icon: Component; title: string; action: string }>()
defineEmits<{ action: [event: MouseEvent] }>()
</script>

<template>
  <section class="list-empty">
    <component :is="icon" :size="26" aria-hidden="true" />
    <h2>{{ title }}</h2>
    <p><slot /></p>
    <button type="button" @click="$emit('action', $event)">{{ action }}</button>
  </section>
</template>

<style scoped>
.list-empty {
  display: grid;
  justify-items: center;
  text-align: center;
  gap: 10px;
  padding: clamp(28px, 7vh, 72px) 18px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
}
.list-empty svg { box-sizing: content-box; padding: 13px; background: var(--primary-soft); color: var(--primary); border-radius: 16px; }
.list-empty h2 { margin: 6px 0 0; font-size: 18px; }
.list-empty p { max-width: 36em; margin: 0; font-size: 14px; line-height: 1.7; color: var(--ink-soft); }
.list-empty button {
  margin-top: 8px;
  padding: 8px 18px;
  border: 1px solid #c9dcff;
  border-radius: 9px;
  background: var(--primary-soft);
  color: var(--primary);
  font-size: 13px;
  font-weight: 650;
  transition: background-color .15s ease, color .15s ease, border-color .15s ease, box-shadow .15s ease;
}
.list-empty button:hover {
  background: var(--primary);
  border-color: var(--primary);
  color: white;
  box-shadow: 0 4px 12px rgba(7, 91, 245, 0.22);
}
</style>
