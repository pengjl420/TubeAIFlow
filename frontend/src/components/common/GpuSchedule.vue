<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import GpuScheduleDetails from './GpuScheduleDetails.vue'
import { ensureNarration, getGpuBindings, getGpuSchedule, type GpuSchedule } from '../../api/cloudGpu'

const schedule = ref<GpuSchedule>()
const loading = ref(false)
const failed = ref(false)
const updated = ref('')
let timer: number | undefined

const bindings = ref<Awaited<ReturnType<typeof getGpuBindings>>>([])
const checking = ref<number>()
const results = ref<Record<number, string>>({})

async function checkService(port: number) {
  checking.value = port
  try {
    results.value[port] = (await ensureNarration(port)).message
  } catch (error) {
    results.value[port] = error instanceof Error ? error.message : '无法检查配音服务'
  } finally {
    checking.value = undefined
    void refresh()
  }
}

async function refresh() {
  if (loading.value) return
  loading.value = true
  try {
    schedule.value = await getGpuSchedule()
    bindings.value = await getGpuBindings()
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
    <div v-for="binding in bindings" :key="binding.visual_port">
      <button type="button" class="secondary-button" :disabled="checking !== undefined"
              @click="checkService(binding.visual_port)">
        {{ checking === binding.visual_port ? '检测中…' : '检测并按需启动配音' }}
        · 连接 {{ binding.visual_port }} / 远端 {{ binding.narration_remote_port }}
      </button>
      <p role="status">{{ results[binding.visual_port] }}</p>
    </div>
    <GpuScheduleDetails v-if="schedule" :schedule="schedule" />
    <small>云配音优先；分镜批次逐个完成（图→视频），同类型单镜可优先插入不切换模型。自动让出的任务会继续排队，用户暂停的任务需手动恢复。许可不代表模型已加载。</small>
  </section>
</template>

<style scoped>
.schedule {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 12px;
  padding: clamp(16px, 2vw, 20px);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  font-size: 14px;
  color: var(--ink);
}
header { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
header button { margin-left: auto; }
h3 { margin: 0; font-size: 16px; }
p { margin: 0; font-size: 13px; }
small { color: var(--muted); font-size: 12px; line-height: 1.6; }
[role=alert] { color: var(--danger); }
</style>
