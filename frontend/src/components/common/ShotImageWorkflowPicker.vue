<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  listComfyWorkflows, previewComfyImageWorkflow, saveShotImageSampling, saveShotImageWorkflow, selectComfyImageWorkflow,
  type ImageWorkflowPreview, type SavedImageWorkflow, type ShotImageConnection,
} from '../../api/shotBooks'

const props = defineProps<{ connection?: ShotImageConnection; disabled: boolean }>()
const emit = defineEmits<{ saved: [port: number, workflow: SavedImageWorkflow] }>()
const presetFile = ref<File>()
const localPositive = ref('')
const localNegative = ref('')
const localOutput = ref('')
const localReferences = ref('')
const localError = ref('')
const localSaved = ref(false)
const samplingSaved = ref(false)
const samplingError = ref('')
const cfg = ref<number | string>(1)
const steps = ref<number | string>(8)

watch(() => props.connection?.image_sampling, sampling => {
  if (sampling) {
    cfg.value = sampling.cfg
    steps.value = sampling.steps
  }
}, { immediate: true })

async function saveSampling() {
  if (!props.connection?.image_sampling || props.disabled || saving.value) return
  if (typeof cfg.value !== 'number' || typeof steps.value !== 'number') return
  const port = props.connection.port
  saving.value = true
  samplingError.value = ''
  samplingSaved.value = false
  try {
    const saved = await saveShotImageSampling(port, { cfg: cfg.value, steps: steps.value })
    if (!disposed) {
      emit('saved', port, saved)
      samplingSaved.value = true
    }
  } catch (reason) {
    if (!disposed) samplingError.value = (reason as Error).message
  } finally {
    saving.value = false
  }
}

async function saveLocal() {
  if (!props.connection || props.disabled || saving.value) return
  const port = props.connection.port
  const file = presetFile.value
  localError.value = ''
  localSaved.value = false
  saving.value = true
  try {
    if (!file || file.size > 2 * 1024 * 1024) throw new Error('请选择不超过 2 MB 的 API 工作流 JSON。')
    const saved = await saveShotImageWorkflow(port, {
      filename: file.name, workflow: await file.text(), positive_node: localPositive.value,
      negative_node: localNegative.value, output_node: localOutput.value,
      reference_nodes: localReferences.value.split(/[\s,，]+/).filter(Boolean),
    })
    if (!disposed) {
      preview.value = undefined
      path.value = ''
      emit('saved', port, saved)
      localSaved.value = true
    }
  } catch (reason) {
    if (!disposed) localError.value = (reason as Error).message
  } finally {
    saving.value = false
  }
}
const paths = ref<string[]>([])
const savedPath = computed(() => props.connection?.image_workflow_path || '')
const path = ref('')
const preview = ref<ImageWorkflowPreview>()
const output = ref('')
const positive = ref('')
const negative = ref('')
const references = ref<string[]>([])
const nextReference = ref('')
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const mapping = computed(() => preview.value?.outputs.find(item => item.id === output.value))
const availableReferences = computed(() => mapping.value?.inputs.filter(item => !references.value.includes(item.id)) || [])
let disposed = false
onBeforeUnmount(() => { disposed = true })

async function refresh() {
  if (!props.connection || loading.value || saving.value) return
  loading.value = true
  error.value = ''
  path.value = ''
  paths.value = []
  preview.value = undefined
  try {
    const result = await listComfyWorkflows(props.connection.port)
    if (disposed) return
    paths.value = result
    if (result.includes(savedPath.value)) path.value = savedPath.value
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
  if (path.value) await loadPreview()
}

function updateMapping() {
  const selected = mapping.value
  const saved = props.connection
  const restore = savedPath.value === path.value && output.value === saved?.image_output_node
  positive.value = restore && !selected?.dynamic_reference_capacity
    ? selected?.prompts.find(item => item.id === saved?.image_positive_node)?.id || ''
    : selected?.suggested_prompt || (selected?.prompts.length === 1 ? selected.prompts[0].id : '')
  negative.value = restore && !selected?.dynamic_reference_capacity
    ? selected?.prompts.find(item => item.id === saved?.image_negative_node)?.id || ''
    : selected?.suggested_negative || ''
  references.value = []
  nextReference.value = ''
  if (restore) {
    references.value = (saved?.image_reference_nodes || [])
      .filter(id => selected?.inputs.some(item => item.id === id))
  }
}

async function loadPreview() {
  preview.value = undefined
  error.value = ''
  if (!props.connection || !path.value) return
  loading.value = true
  try {
    preview.value = await previewComfyImageWorkflow(props.connection.port, path.value)
    const savedOutput = path.value === savedPath.value ? props.connection.image_output_node : undefined
    output.value = savedOutput !== undefined
      ? preview.value.outputs.find(item => item.id === savedOutput)?.id || ''
      : preview.value.outputs.length === 1 ? preview.value.outputs[0].id : ''
    updateMapping()
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    loading.value = false
  }
}

async function save() {
  localSaved.value = false
  if (!props.connection || !preview.value || !mapping.value || !positive.value ||
    positive.value === negative.value || props.disabled || loading.value || saving.value) return
  const port = props.connection.port
  saving.value = true
  error.value = ''
  try {
    const saved = await selectComfyImageWorkflow(port, {
      path: path.value, sha256: preview.value.sha256, output_node: output.value,
      positive_node: positive.value, negative_node: negative.value, reference_nodes: references.value,
    })
    if (!disposed) emit('saved', port, saved)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <details class="cloud-disclosure" @toggle="($event.target as HTMLDetailsElement).open && refresh()">
    <summary>图片生成工作流 <span class="config-state" :class="{ configured: connection?.image_output_node }">{{ connection?.image_output_node ? '已配置' : '待配置' }}</span></summary>
    <p v-if="savedPath">已保存 <strong>{{ savedPath }}</strong></p>
    <p v-if="connection?.image_output_node && !preview">
      已保存节点 · 输出 {{ connection.image_output_node }} · 正向 {{ connection.image_positive_node }}
      <template v-if="connection.image_negative_node"> · 负向 {{ connection.image_negative_node }}</template>
      <template v-if="connection.image_reference_nodes?.length"> · 参考图 {{ connection.image_reference_nodes.join('、') }}</template>
      <template v-if="connection.image_dynamic_reference_capacity"> · 自动绑定最多 {{ connection.image_dynamic_reference_capacity }} 张参考图</template>
    </p>
    <p v-if="!connection">请先验证并保存 SSH 隧道。</p>
    <form v-if="connection?.image_sampling" @submit.prevent="saveSampling" @input="samplingSaved = false">
      <fieldset :disabled="disabled || saving">
        <div class="field-row">
          <label class="compact-field">CFG
            <input v-model.number="cfg" type="number" min="0" max="100" step="any" required>
          </label>
          <label class="compact-field">采样步数
            <input v-model.number="steps" type="number" min="1" max="10000" step="1" required>
          </label>
        </div>
        <div class="actions"><button class="primary-button">保存采样参数</button></div>
      </fieldset>
      <p v-if="samplingError" role="alert">{{ samplingError }}</p>
      <p v-if="samplingSaved" role="status">已保存采样参数。新建图片任务将使用这组参数。</p>
    </form>
    <form v-if="connection" @submit.prevent="save">
      <fieldset :disabled="disabled || loading || saving">
        <label class="workflow-field">云端 API 工作流
          <select v-model="path" @change="loadPreview">
            <option value="">{{ loading ? '正在读取…' : '请选择图片工作流' }}</option>
            <option v-for="item in paths" :key="item" :value="item">{{ item }}</option>
          </select>
        </label>
        <div v-if="preview" class="field-row">
          <label>图片输出节点
            <select v-model="output" @change="updateMapping">
              <option value="">请选择</option>
              <option v-for="item in preview.outputs" :key="item.id" :value="item.id">{{ item.label }} · {{ item.id }}</option>
            </select>
          </label>
          <template v-if="mapping">
            <label>正向提示词节点
              <select v-model="positive" required :disabled="!!mapping.dynamic_reference_capacity">
                <option value="">请选择</option>
                <option v-for="item in mapping.prompts" :key="item.id" :value="item.id">{{ item.label }} · {{ item.id }}</option>
              </select>
            </label>
            <label>负向提示词节点（可选）
              <select v-model="negative" :disabled="!!mapping.dynamic_reference_capacity">
                <option value="">使用工作流原值</option>
                <option v-for="item in mapping.prompts" :key="item.id" :value="item.id" :disabled="item.id === positive">
                  {{ item.label }} · {{ item.id }}
                </option>
              </select>
            </label>
          </template>
        </div>
        <template v-if="mapping">
          <ol v-if="references.length" class="reference-nodes">
            <li v-for="id in references" :key="id">
              {{ mapping.inputs.find(item => item.id === id)?.label }} · {{ id }}
              <button type="button" class="secondary-button" @click="references = references.filter(item => item !== id)">移除</button>
            </li>
          </ol>
          <p v-if="mapping.dynamic_reference_capacity">按镜头关联顺序自动绑定最多 {{ mapping.dynamic_reference_capacity }} 张参考图。</p>
          <label v-if="availableReferences.length && references.length < 5">参考图节点（按使用顺序添加）
            <select v-model="nextReference" @change="references.push(nextReference); nextReference = ''">
              <option value="" disabled>添加 LoadImage 节点</option>
              <option v-for="item in availableReferences" :key="item.id" :value="item.id">{{ item.label }} · {{ item.id }}</option>
            </select>
          </label>
        </template>
        <div class="actions">
          <button :disabled="!mapping || !positive || positive === negative" class="primary-button">{{ saving ? '保存中…' : '保存工作流' }}</button>
          <button type="button" class="secondary-button" @click="refresh">刷新列表</button>
        </div>
      </fieldset>
      <p v-if="!loading && !paths.length && !error">云端工作流目录中没有 JSON 文件。</p>
      <p v-if="error" role="alert">{{ error }}</p>
    </form>
    <details v-if="connection" class="advanced-config">
      <summary>导入本地 API JSON</summary>
      <form @submit.prevent="saveLocal">
        <fieldset :disabled="disabled || loading || saving">
          <label class="workflow-field">图片工作流文件
            <input type="file" accept=".json,application/json" required @change="presetFile = ($event.target as HTMLInputElement).files?.[0]; localSaved = false">
          </label>
          <div class="field-row">
            <label class="compact-field">正向节点 ID<input v-model.trim="localPositive" placeholder="FLUX 3 Klein 生产版可留空"></label>
            <label class="compact-field">负向节点 ID（可选）<input v-model.trim="localNegative"></label>
            <label class="compact-field">输出节点 ID<input v-model.trim="localOutput" placeholder="FLUX 3 Klein 生产版可留空"></label>
          </div>
          <label>参考图节点 ID（可选）<input v-model.trim="localReferences" placeholder="按使用顺序填写，以逗号分隔"></label>
          <div class="actions"><button class="primary-button">保存图片工作流</button></div>
        </fieldset>
        <p v-if="localError" role="alert">{{ localError }}</p>
        <p v-if="localSaved" role="status">已保存图片工作流。</p>
      </form>
    </details>
  </details>
</template>
