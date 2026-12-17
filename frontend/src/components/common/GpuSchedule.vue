<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import GpuScheduleDetails from './GpuScheduleDetails.vue'
import { getGpuSchedule, type GpuSchedule } from '../../api/cloudGpu'

const schedule = ref<GpuSchedule>()
const loading = ref(false)
const failed = ref(false)
const updated = ref('')
let timer: number | undefined

async function refresh() {
  if (loading.value) return
  loading.value = true
  try {
    schedule.value = await getGpuSchedule()
    updated.value = new Date().toLocaleTimeString()
    failed.value = false
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void refresh()
  timer = window.setInterval(() => { if (!document.hidden) void refresh() }, 5000)
})
onBeforeUnmount(() => window.clearInterval(timer))
</script>

<template>
  <section class="schedule" aria-label="单卡调度">
    <header>
      <h3>单卡调度</h3>
      <small>全部连接 · 本地记录 {{ updated }}</small>
      <button class="secondary-button" type="button" :disabled="loading" @click="refresh">
        {{ loading ? '读取中…' : '刷新队列' }}
      </button>
    </header>
    <p v-if="failed" role="alert">无法更新调度信息。{{ schedule ? '以下为上次读取的记录。' : '请检查本地引擎。' }}</p>
    <GpuScheduleDetails v-if="schedule" :schedule="schedule" />
    <small>云配音优先；分镜批次逐个完成（图→视频），同类型单镜可优先插入不切换模型。自动让出的任务会继续排队，用户暂停的任务需手动恢复。许可不代表模型已加载。</small>
  </section>
</template>

<style scoped>
.schedule { display: grid; grid-template-columns: minmax(0, 1fr); min-width: 0; gap: 12px; padding: 16px; border: 1px solid #8996aa55; border-radius: 12px; font-size: 14px; color: var(--ink); }
header { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
header button { margin-left: auto; }
h3, p { margin: 0; }
small { color: var(--muted); font-size: 12px; line-height: 1.6; }
[role=alert] { color: var(--danger); }
</style>
