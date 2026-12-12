<script setup lang="ts">
defineProps<{ label: string }>()
</script>

<template>
  <div class="list-skeleton" role="status">
    <span class="taf-visually-hidden">{{ label }}</span>
    <div v-for="row in 5" :key="row" aria-hidden="true"><i /><i /><i /></div>
  </div>
</template>

<style scoped>
.list-skeleton { display: grid; gap: 12px; padding-block: 14px; }
.list-skeleton div { background: var(--surface, white); border-radius: 10px; padding: 20px;
  display: grid; grid-template-columns: 2fr 1fr 15%; gap: 12%; }
i { background: #e7edf5; height: 14px; border-radius: 6px; }
@media (prefers-reduced-motion: no-preference) {
  i { animation: breathe 1.5s ease-in-out infinite alternate; }
}
@keyframes breathe { to { opacity: .45; } }
</style>
