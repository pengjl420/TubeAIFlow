<script setup lang="ts">
import GpuSchedule from '../../components/common/GpuSchedule.vue'
import CloudGenerationSettings from '../../components/common/CloudGenerationSettings.vue'
</script>

<template>
  <div class="gpu-page">
    <GpuSchedule />
    <CloudGenerationSettings />
  </div>
</template>

<style scoped>
.gpu-page {
  max-width: 1320px;
  margin: 0 auto;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 14px;
  padding: 0 4px 28px;
}

@media (max-width: 680px) {
  .gpu-page {
    padding-inline: 0;
  }
}
</style>
