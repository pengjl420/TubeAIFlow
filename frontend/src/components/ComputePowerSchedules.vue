<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { X } from 'lucide-vue-next'
import { cancelPowerSchedule, createPowerSchedules, listPowerSchedules, type ComputeInstance, type PowerSchedule } from '../api/compute'
import { isDrawerBackdropClick } from '../utils/dialog'

const props = defineProps<{ instance: ComputeInstance; connectionId: string; connectionName: string }>()
const emit = defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
const startAt = ref('')
const stopAt = ref('')
const schedules = ref<PowerSchedule[]>([])
const ready = ref(false)
const refreshing = ref(false)
const saving = ref(false)
const error = ref('')
const refreshError = ref('')
const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const formatTime = (timestamp: number) => dateTime.format(timestamp * 1000)
const labels: Record<string, string> = {
  pending: '待执行', running: '执行中', accepted: '平台已受理', skipped: '已处于目标状态',
  failed: '执行失败', unknown: '结果待确认', missed: '已错过', cancelled: '已取消',
}

async function refresh() {
  if (refreshing.value || saving.value) return
  refreshing.value = true
  try {
    schedules.value = await listPowerSchedules(props.connectionId, props.instance.instance_id)
    refreshError.value = ''
    ready.value = true
  } catch (err) {
    refreshError.value = err instanceof Error ? err.message : '读取计划失败'
  } finally {
    refreshing.value = false
  }
}

async function change(operation: () => Promise<void>) {
  if (saving.value || refreshing.value) return
  saving.value = true
  error.value = ''
  try {
    await operation()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '更新计划失败'
  } finally {
    saving.value = false
    await refresh()
  }
}

function save() {
  void change(async () => {
    const start = startAt.value ? new Date(startAt.value).toISOString() : null
    const stop = !props.instance.is_spot && stopAt.value ? new Date(stopAt.value).toISOString() : null
    await createPowerSchedules(props.connectionId, props.instance.instance_id, start, stop)
    startAt.value = ''
    stopAt.value = ''
  })
}

onMounted(() => {
  dialog.value?.showModal()
  void refresh()
})
</script>

<template>
  <dialog ref="dialog" class="schedule-drawer taf-drawer" aria-labelledby="gpu-schedule-title"
    @click.self="isDrawerBackdropClick($event) && dialog?.close()" @close="emit('close')">
    <header class="taf-drawer-header">
      <h2 id="gpu-schedule-title">定时开关机</h2>
      <button type="button" aria-label="关闭定时开关机" autofocus @click="dialog?.close()"><X :size="18" /></button>
    </header>
    <div class="taf-drawer-body">
      <p>{{ connectionName }} · {{ instance.name || instance.instance_id }}</p>
      <p class="muted">时间以 {{ zone }} 为准。每次可填写一个或两个时间，保存后可继续添加单次计划。请保持 TubeAiFolw 后端运行，超过计划时间 5 分钟后将跳过。</p>
      <p class="muted">{{ instance.is_spot ? '抢占式实例仅支持定时开机。' : '开机后按平台规则计费，定时关机会中断实例上的运行任务。' }}</p>
      <form @submit.prevent="save">
        <fieldset :disabled="saving || !ready">
          <label>开机时间
            <input v-model="startAt" type="datetime-local" />
          </label>
          <label v-if="!instance.is_spot">关机时间
            <input v-model="stopAt" type="datetime-local" />
          </label>
          <button class="primary" type="submit" :disabled="refreshing || (!startAt && !stopAt)">{{ saving ? '正在更新…' : '添加计划' }}</button>
        </fieldset>
      </form>
      <p v-if="error" class="error-box" role="alert">{{ error }}</p>
      <div class="section-heading">
        <h3>计划记录</h3>
        <button type="button" :disabled="refreshing || saving" @click="refresh">{{ refreshing ? '刷新中…' : '刷新计划' }}</button>
      </div>
      <p v-if="refreshError" class="error-box" role="alert">{{ refreshError }}</p>
      <p v-else-if="!ready" class="muted">正在读取计划…</p>
      <p v-else-if="!schedules.length" class="muted">暂无定时计划。</p>
      <ul v-if="schedules.length" class="schedule-list">
        <li v-for="item in schedules" :key="item.id">
          <div class="schedule-row">
            <strong>{{ item.action === 'start' ? '开机' : '关机' }} · {{ formatTime(item.scheduled_at) }}</strong>
            <span>{{ labels[item.status] || item.status }}</span>
          </div>
          <p v-if="item.finished_at || item.result" class="muted">{{ item.finished_at ? `${formatTime(item.finished_at)} · ` : '' }}{{ item.result }}</p>
          <button v-if="item.status === 'pending'" type="button" :disabled="saving || refreshing" @click="change(() => cancelPowerSchedule(connectionId, item.id))">取消计划</button>
        </li>
      </ul>
    </div>
  </dialog>
</template>

<style scoped src="../cloud-gpu.css"></style>
<style scoped>
.schedule-drawer[open] { display: flex; flex-direction: column; }
.schedule-drawer .taf-drawer-body { padding: 0 22px 16px; }
.schedule-drawer input{box-sizing:border-box}
.schedule-drawer form + p{margin-top:12px}
.schedule-list{list-style:none;margin:0;padding:0}
.schedule-list li{border-top:1px solid var(--line);padding:14px 0}
.schedule-row{display:flex;justify-content:space-between;gap:12px;margin-bottom:8px}
.schedule-row span{color:var(--muted);font-size:13px}
.schedule-list p{margin:0}
</style>
