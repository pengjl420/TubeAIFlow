<script setup lang="ts">
import { isDrawerBackdropClick } from '../../utils/dialog'
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { RefreshCw, Power, Square, X, ScrollText, Clock } from 'lucide-vue-next'
import ComputePowerSchedules from '../../components/ComputePowerSchedules.vue'
import CloudGPUDispatch from '../../components/CloudGPUDispatch.vue'
import CloudGenerationSettings from '../../components/common/CloudGenerationSettings.vue'
import { confirmAction } from '../../services/feedback'
import { ApiError } from '../../api/client'
import { createComputeConnection, listComputeConnections, listComputeInstances, powerComputeInstance, type ComputeConnection, type ComputeInstance, type ConnectionInput } from '../../api/compute'

type Resource = ComputeInstance & { connection: ComputeConnection }
type Snapshot = { instances: ComputeInstance[]; error: string; updatedAt: string }
const form = reactive<ConnectionInput>({ name: '', public_key: '', private_key: '', region: '', zone: '', project_id: '' })
const saving = ref(false)
const saveError = ref('')
const message = ref('')
const connections = ref<ComputeConnection[]>([])
const snapshots = ref<Record<string, Snapshot>>({})
const refreshing = ref(false)
const error = ref('')
const pending = ref<Record<string, boolean>>({})
const history = ref<{ key: string; time: string; operation: string; result: string }[]>([])
const logTarget = ref<Resource | null>(null)
const logDialog = ref<HTMLDialogElement>()
const scheduleTarget = ref<Resource | null>(null)
const resources = computed(() => connections.value.flatMap(connection => (snapshots.value[connection.id]?.instances || []).map(instance => ({ ...instance, connection }))))
const logs = computed(() => history.value.filter(item => item.key === (logTarget.value ? key(logTarget.value) : '')))
const states: Record<string, string> = { Running: '运行中', Stopped: '已关机', Starting: '启动中', Stopping: '关机中', Install: '安装中', Rebooting: '重启中' }
let refreshRequest: Promise<void> | undefined
let disposed = false
const generations: Record<string, number> = {}
async function openLog(item: Resource) {
  logTarget.value = item
  await nextTick()
  logDialog.value?.showModal()
}

const key = (item: Resource) => `${item.connection.id}:${item.instance_id}`
function describe(err: unknown) {
  return `${err instanceof Error ? err.message : '操作失败'}${err instanceof ApiError && err.code ? `（${err.code}）` : ''}`
}
function refresh() {
  if (disposed) return
  refreshRequest ??= loadInstances().finally(() => {
    refreshRequest = undefined
    refreshing.value = false
  })
  return refreshRequest
}

async function loadInstances() {
  refreshing.value = true
  try {
    const rows = await listComputeConnections()
    if (disposed) return
    connections.value = rows
    error.value = ''
    await Promise.allSettled(rows.map(async connection => {
      const generation = generations[connection.id] || 0
      try {
        const instances: ComputeInstance[] = []
        let offset = 0
        while (!disposed) {
          const page = await listComputeInstances(connection.id, offset, 100)
          instances.push(...page.instances)
          offset += page.instances.length
          if (offset >= page.total) break
          if (!page.instances.length) throw new Error('实例列表尚未读取完整，请稍后刷新')
        }
        if (!disposed && generation === (generations[connection.id] || 0)) snapshots.value[connection.id] = { instances: [...new Map(instances.map(item => [item.instance_id, item])).values()], error: '', updatedAt: new Date().toLocaleString() }
      } catch (err) {
        if (!disposed && generation === (generations[connection.id] || 0)) snapshots.value[connection.id] = { instances: snapshots.value[connection.id]?.instances || [], updatedAt: snapshots.value[connection.id]?.updatedAt || '', error: describe(err) }
      }
    }))
  } catch (err) { if (!disposed) error.value = describe(err) }
}
function disabledReason(item: Resource, action: 'start' | 'stop') {
  if (pending.value[key(item)]) return '正在处理此实例的操作'
  if (error.value || snapshots.value[item.connection.id]?.error) return '状态待确认，请刷新实例列表'
  if (action === 'stop' && item.is_spot) return '抢占式实例不支持手动关机'
  if (item.state !== (action === 'start' ? 'Stopped' : 'Running')) return action === 'start' ? '仅已关机实例可开机' : '仅运行中实例可关机'
  return ''
}
async function power(item: Resource, action: 'start' | 'stop') {
  if (disabledReason(item, action)) return
  const id = key(item)
  const label = action === 'start' ? '开机' : '关机'
  pending.value[id] = true
  try {
    const confirmed = await confirmAction({ title: `确认${label}实例`, description: `${item.connection.name} · ${item.name || item.instance_id}（${item.instance_id}）`, detail: action === 'start' ? '开机后将按平台规则计费。' : '关机将中断此实例上正在运行的任务。', confirmText: `确认${label}` })
    if (!confirmed || disposed) return
    let result: string
    try {
      await powerComputeInstance(item.connection.id, item.instance_id, action)
      result = '请求已受理，等待平台状态更新'
    } catch (err) { result = describe(err) + '；请等待状态刷新确认结果，请勿直接重复提交' }
    if (disposed) return
    generations[item.connection.id] = (generations[item.connection.id] || 0) + 1
    history.value.unshift({ key: id, time: new Date().toLocaleString(), operation: `${label} · ${item.name || item.instance_id}`, result })
    // Keep this resource disabled until a subsequent successful query completes.
    snapshots.value[item.connection.id] = { ...snapshots.value[item.connection.id]!, error: '操作已提交，正在重新确认实例状态' }
    await refreshRequest
    await refresh()
  } finally { delete pending.value[id] }
}
async function save() {
  if (saving.value) return
  saving.value = true
  saveError.value = ''
  message.value = ''
  try {
    const row = await createComputeConnection({ ...form })
    if (disposed) return
    form.public_key = ''
    form.private_key = ''
    form.name = ''
    message.value = '平台连接已保存。'
    await refreshRequest
    if (disposed) return
    if (!connections.value.some(connection => connection.id === row.id)) connections.value.push(row)
    await refresh()
  } catch (err) {
    saveError.value = describe(err)
  } finally {
    saving.value = false
  }
}

onMounted(() => { void refresh() })
onUnmounted(() => { disposed = true })
</script>

<template>
  <div class="gpu-page">
    <Teleport defer to="#settings-header-actions">
      <button class="secondary-button" type="button" :disabled="refreshing" @click="refresh">
        <RefreshCw aria-hidden="true" />{{ refreshing ? '刷新中…' : '刷新 GPU 实例' }}
      </button>
    </Teleport>
    <section class="gpu-card" aria-labelledby="platform-connections-title">
      <div class="section-heading">
        <h2 id="platform-connections-title">平台连接</h2>
      </div>
      <p v-if="error" class="error-box" role="alert">{{ error }}</p>
      <details class="platform-connections">
        <summary class="disclosure-summary">
          <strong>优云智算</strong>
          <span class="connection-count">{{ error ? '读取失败' : refreshing && !connections.length ? '正在读取…' : `${connections.length} 个连接` }}</span>
        </summary>
        <div class="platform-connection-body">
          <ul v-if="connections.length" class="connection-list" aria-label="已保存连接">
            <li v-for="connection in connections" :key="connection.id" class="connection-info">
              <strong><span class="connection-dot" :class="{ failed: snapshots[connection.id]?.error, waiting: !snapshots[connection.id]?.updatedAt }"></span>{{ connection.name }}</strong>
              <span>{{ connection.region || '全部地域' }} / {{ connection.zone || '全部可用区' }}</span>
              <span>最近成功刷新：{{ snapshots[connection.id]?.updatedAt || '等待查询' }}</span>
            </li>
          </ul>
          <p v-if="message" class="success-box" role="status">{{ message }}</p>
          <details class="accesskey-settings">
            <summary class="disclosure-summary">新增连接 · 配置 AccessKey</summary>
            <div class="accesskey-body">
              <p class="muted">在优云智算「账户中心 → API 密钥」获取公私钥。保存后由本地引擎加密保管。</p>
              <p v-if="saveError" class="error-box" role="alert">{{ saveError }}</p>
              <form class="accesskey-form" @submit.prevent="save"><fieldset :disabled="saving">
                <label>连接名称<input v-model="form.name" required maxlength="100" placeholder="例如：我的出图实例" /></label>
                <label>AccessKey ID（公钥）<input v-model="form.public_key" type="password" required autocomplete="off" spellcheck="false" /></label>
                <label>AccessKey Secret（私钥）<input v-model="form.private_key" type="password" required autocomplete="new-password" spellcheck="false" /></label>
                <details class="query-options"><summary>查询范围（可选，默认全部实例）</summary><div class="fields"><label>地域（可选）<input v-model="form.region" maxlength="100" placeholder="填写平台 API 标识" /></label><label>可用区（可选）<input v-model="form.zone" maxlength="100" placeholder="填写平台 API 标识" /></label></div>
                  <label>项目 ID（可选）<input v-model="form.project_id" maxlength="100" /></label>
                </details>
                <button class="primary" type="submit">{{ saving ? '保存中…' : '保存平台连接' }}</button>
              </fieldset></form>
              <a href="https://www.compshare.cn/docs/gpus/operationexample" target="_blank" rel="noopener noreferrer">官方接口与密钥说明 ↗</a>
            </div>
          </details>
        </div>
      </details>
      <p v-for="connection in connections.filter(item => snapshots[item.id]?.error)" :key="connection.id" class="error-box" role="alert">{{ connection.name }}：{{ snapshots[connection.id]?.error }}（保留上次数据）</p>
      <section v-if="connections.length" class="instance-section" aria-labelledby="gpu-instance-title">
        <div class="section-heading"><h3 id="gpu-instance-title">GPU 实例</h3><span class="instance-count">{{ resources.length }} 个实例</span></div>
        <div class="table-scroll" tabindex="0" role="region" aria-label="GPU 实例表格"><table><thead><tr><th>实例 / 平台连接</th><th>状态</th><th>地域 / 可用区</th><th>GPU</th><th>类型</th><th>操作</th></tr></thead><tbody>
          <tr v-for="item in resources" :key="key(item)">
            <td><strong>{{ item.name || '未命名实例' }}</strong><small>{{ item.instance_id }}</small><small>{{ item.connection.name }}</small></td>
            <td><span class="status-pill" :class="{ running: item.state === 'Running' }">{{ states[item.state] || item.state }}</span><small v-if="error || snapshots[item.connection.id]?.error">状态待更新</small></td>
            <td>{{ item.region || '—' }}<small>{{ item.zone || '—' }}</small></td>
            <td>{{ item.gpu_type || '未提供型号' }} × {{ item.gpu_count }}</td>
            <td>{{ item.is_spot ? '抢占式' : '非抢占式' }}</td>
            <td><div class="row-actions">
              <span :title="disabledReason(item, 'start')"><button class="primary" :disabled="!!disabledReason(item, 'start')" @click="power(item, 'start')"><Power :size="14" />开机</button></span>
              <span :title="disabledReason(item, 'stop')"><button :disabled="!!disabledReason(item, 'stop')" @click="power(item, 'stop')"><Square :size="14" />关机</button></span>
              <button @click="scheduleTarget = item"><Clock :size="14" />定时开关机</button>
              <button @click="openLog(item)"><ScrollText :size="14" />操作日志</button>
            </div></td>
          </tr>
          <tr v-if="!resources.length"><td colspan="6" class="empty">{{ refreshing ? '正在读取实例…' : '暂无实例，请检查连接配置和查询范围。' }}</td></tr>
        </tbody></table></div>
      </section>
    </section>

    <CloudGPUDispatch :resources="resources" />
    <CloudGenerationSettings />
    <dialog v-if="logTarget" ref="logDialog" class="log-drawer taf-drawer" aria-labelledby="gpu-log-title"
      @click.self="isDrawerBackdropClick($event) && logDialog?.close()" @close="logTarget = null">
      <header class="taf-drawer-header">
        <h2 id="gpu-log-title">操作日志</h2>
        <button type="button" autofocus aria-label="关闭操作日志" @click="logDialog?.close()"><X :size="18" /></button>
      </header>
      <div class="taf-drawer-body">
        <p>{{ logTarget.connection.name }} · {{ logTarget.name || logTarget.instance_id }}</p>
        <p class="muted">{{ logTarget.instance_id }} · 本次页面会话全部操作记录</p>
        <p v-if="!logs.length" class="empty">此实例暂无操作记录。</p>
        <ol class="log-list">
          <li v-for="(entry, index) in logs" :key="index">
            <time>{{ entry.time }}</time><strong>{{ entry.operation }}</strong><p>{{ entry.result }}</p>
          </li>
        </ol>
      </div>
    </dialog>
    <ComputePowerSchedules v-if="scheduleTarget" :instance="scheduleTarget" :connection-id="scheduleTarget.connection.id"
      :connection-name="scheduleTarget.connection.name" @close="scheduleTarget = null" />
  </div>
</template>
<style scoped src="../../cloud-gpu.css"></style>
<style scoped>
.log-drawer[open] { display: flex; flex-direction: column; }
.log-drawer .taf-drawer-body { padding: 0 22px 16px; }
.gpu-page { padding: 0 24px 16px; gap: 12px; grid-template-columns: minmax(0, 1fr); }
.gpu-card { padding: 16px; }
.section-heading { margin-bottom: 12px; }
.connection-count, .instance-count { font-size: 12px; color: var(--muted); white-space: nowrap; }
.instance-section { margin-top: 16px; }
.instance-section h3 { margin: 0; font-size: 15px; }
.platform-connections, .accesskey-settings { border: 1px solid var(--line); border-radius: 9px; }
.gpu-card > .error-box { margin-block: 8px; }
.disclosure-summary {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 42px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--surface-soft);
  cursor: pointer;
  list-style: none;
  font-size: 14px;
}
.disclosure-summary::-webkit-details-marker { display: none; }
.disclosure-summary::after { content: '⌄'; color: var(--muted); margin-inline-start: auto; }
details[open] > .disclosure-summary::after { content: '⌃'; }
.platform-connection-body, .accesskey-body { padding: 12px; }
.platform-connection-body { display: grid; gap: 12px; }
.connection-list { display: grid; gap: 8px; margin: 0; padding: 0; list-style: none; }
.connection-info {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 16px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  color: var(--muted);
  font-size: 13px;
  overflow-wrap: anywhere;
}
.connection-info strong { color: var(--ink); }
.connection-dot { display: inline-block; width: 6px; height: 6px; margin-inline-end: 6px; border-radius: 50%; background: var(--success); vertical-align: middle; }
.connection-dot.waiting { background: var(--muted); }
.connection-dot.failed { background: var(--danger); }
.query-options summary { cursor: pointer; font-size: 13px; color: var(--ink-soft); }
.query-options .fields { margin: 12px 0; }
.accesskey-form { max-width: 540px; margin: 0 0 12px; }
.accesskey-form button { justify-self: start; }
.accesskey-body > .error-box { margin-bottom: 12px; }
@media (max-width: 680px) { .gpu-page { padding-inline: 0; } }
.row-actions{display:flex;gap:8px}.status-pill{padding:6px 10px;border-radius:20px;background:var(--surface-soft);color:var(--muted)}.status-pill.running{background:var(--success-soft);color:var(--success)}.log-drawer{width:min(520px,100%);height:100%;overflow-y:auto;background:var(--surface);color:var(--ink);padding:28px;box-shadow:-8px 0 30px #0002;box-sizing:border-box;overflow-wrap:anywhere}.log-drawer h2{margin:0}.log-list{list-style:none;padding:0}.log-list li{border-top:1px solid var(--line);padding:18px 0}.log-list time{display:block;color:var(--muted);font-size:12px;margin-bottom:8px}.log-list p{white-space:pre-wrap;line-height:1.7;margin-bottom:0}
</style>
