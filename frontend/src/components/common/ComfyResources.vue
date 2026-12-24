<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { getComfyResources, type ComfyResources } from '../../api/shotBooks'

const props = defineProps<{ port: number }>()
const stats = ref<ComfyResources>()
const error = ref(false)
const loading = ref(false)
const updated = ref('')
let timer: number | undefined
let disposed = false

function usage(used: number | null, total: number | null) {
  if (!total || used == null || used < 0 || used > total) return '未知'
  return `${(used / 2 ** 30).toFixed(1)} / ${(total / 2 ** 30).toFixed(1)} GiB · ${Math.round(100 * used / total)}%`
}

async function refresh() {
  if (loading.value) return
  loading.value = true
  try {
    stats.value = await getComfyResources(props.port)
    updated.value = new Date().toLocaleTimeString()
    error.value = false
  } catch {
    error.value = true
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void refresh()
  timer = window.setInterval(() => {
    if (!disposed && !document.hidden) void refresh()
  }, 15000)
})
onBeforeUnmount(() => {
  disposed = true
  window.clearInterval(timer)
})
</script>

<template>
  <section class="resources" aria-label="ComfyUI 资源监控">
    <header><strong>资源监控</strong>
      <small v-if="updated">上次更新 {{ updated }}</small>
      <button type="button" class="secondary-button" :disabled="loading" @click="refresh">
        {{ loading ? '读取中…' : '刷新资源' }}
      </button>
    </header>
    <span v-if="error" role="status">资源读取失败，请检查实例和隧道连接。</span>
    <template v-else-if="stats">
      <div :class="{ warn: stats.total && stats.used && stats.used >= stats.total * 0.8 }">
        {{ stats.container ? '容器内存（cgroup）' : stats.total ? '系统内存（ComfyUI 上报，容器限额未知）' : '内存（无可用读数）' }}
        {{ usage(stats.used, stats.total) }}
      </div>
      <div v-if="!stats.devices.length">显存未知 · ComfyUI 未返回设备信息</div>
      <div v-for="(device, i) in stats.devices" :key="i">
        {{ device.name }} · 显存（ComfyUI 上报）
        {{ usage(device.vram_total && device.vram_free != null ? device.vram_total - device.vram_free : null, device.vram_total) }}
      </div>
      <div>运行中 {{ stats.running }} · 等待中 {{ stats.pending }} · 最近清理请求
        {{ stats.requested_at ? new Date(stats.requested_at).toLocaleString() : '本次启动暂无' }}
      </div>
    </template>
    <small>当前端口 {{ port }} · 每 15 秒刷新。托管交接另行核对物理显存。容器内存达到 80% 时暂停提交，确认低于 70% 后恢复。</small>
  </section>
</template>

<style scoped>
.resources {
  display: grid;
  gap: 8px;
  margin-top: 12px;
  padding: 14px 16px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 13.5px;
  overflow-wrap: anywhere;
}
header { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
header button { margin-left: auto; }
small { color: var(--ink-soft); font-size: 12px; line-height: 1.5; }
.warn { color: #b8750b; font-weight: 600; }
</style>
