<script setup lang="ts">
import { groupNames, scheduleStates, type GpuSchedule } from '../../api/cloudGpu'

defineProps<{ schedule: GpuSchedule }>()
</script>

<template>
  <dl>
    <div><dt>在途工作流</dt><dd>{{ schedule.current ? groupNames[schedule.current] : '无' }}</dd></div>
    <div><dt>下一优先组</dt><dd>{{ schedule.target ? groupNames[schedule.target] : '暂无就绪任务' }}</dd></div>
    <div><dt>当前许可</dt><dd>{{ schedule.permit ? groupNames[schedule.permit] : '未放行' }}
      <small v-if="schedule.permit && schedule.port"> · {{ schedule.port }}</small></dd></div>
  </dl>
  <p v-if="schedule.reason" role="status">{{ schedule.reason }}
    <span v-if="schedule.retry_at"> · {{ new Date(schedule.retry_at * 1000).toLocaleTimeString() }} 后重试</span>
  </p>
  <div v-if="schedule.items.length" class="queue" tabindex="0" aria-label="云端任务顺序">
    <table>
      <thead><tr><th>顺序</th><th>任务</th><th>模型组</th><th>端口</th><th>状态</th></tr></thead>
      <tbody>
        <tr v-for="row in schedule.items" :key="row.kind + row.id">
          <td>{{ row.position ?? '—' }}</td>
          <td>{{ row.title }} <small>{{ row.kind }} · {{ row.id.slice(0, 10) }}</small></td>
          <td>{{ groupNames[row.phase] }}</td><td>{{ row.port ?? '未知' }}</td>
          <td :class="{ auto: row.state === 'yielded', paused: row.paused }">
            {{ scheduleStates[row.state] }}
            <span v-if="row.paused && row.state !== 'paused'"> · 已暂停后续提交</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-else>当前没有云端生成任务。</p>
</template>

<style scoped>
p, dl, dd { margin: 0; }
small, dt, th { color: var(--muted); font-size: 12px; line-height: 1.6; }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 8px; }
dl div { padding: 10px 12px; border-radius: 8px; background: #8996aa10; }
dd { margin-top: 3px; font-weight: 600; }
.queue { max-height: 290px; overflow: auto; min-width: 0; }
table { border-collapse: collapse; width: 100%; text-align: left; font-size: 13px; }
th, td { padding: 8px; white-space: nowrap; border-bottom: 1px solid #8996aa30; }
td:nth-child(2) { white-space: normal; min-width: 145px; overflow-wrap: anywhere; }
td small { display: block; }
.auto { color: var(--primary); }
.paused { color: var(--danger); }
</style>
