<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import {
  listComfyWorkflows, previewComfyImageWorkflow, selectComfyImageWorkflow,
  type ImageWorkflowPreview, type SavedImageWorkflow, type ShotImageConnection,
} from '../../api/shotBooks'

const props = defineProps<{ connection?: ShotImageConnection; disabled: boolean }>()
const emit = defineEmits<{ saved: [port: number, workflow: SavedImageWorkflow] }>()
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
    <summary>图片生成工作流</summary>
    <p v-if="connection?.image_workflow_path">当前使用 {{ connection.image_workflow_path }}</p>
    <p v-if="connection?.image_output_node && !preview">
      已保存节点 · 输出 {{ connection.image_output_node }} · 正向 {{ connection.image_positive_node }}
      <template v-if="connection.image_negative_node"> · 负向 {{ connection.image_negative_node }}</template>
      <template v-if="connection.image_reference_nodes?.length"> · 参考图 {{ connection.image_reference_nodes.join('、') }}</template>
      <template v-if="connection.image_dynamic_reference_capacity"> · 自动绑定最多 {{ connection.image_dynamic_reference_capacity }} 张参考图</template>
    </p>
    <p v-if="!connection">请先保存云端连接。</p>
    <form v-else class="image-workflow-form" @submit.prevent="save">
      <fieldset :disabled="disabled || loading || saving">
        <label>ComfyUI API 工作流
          <select v-model="path" @change="loadPreview">
            <option value="">{{ loading ? '正在读取…' : '请选择图片工作流' }}</option>
            <option v-for="item in paths" :key="item" :value="item">{{ item }}</option>
          </select>
        </label>
        <label v-if="preview">图片保存节点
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
          <ol v-if="references.length">
            <li v-for="id in references" :key="id">
              {{ mapping.inputs.find(item => item.id === id)?.label }} · {{ id }}
              <button type="button" @click="references = references.filter(item => item !== id)">移除</button>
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
          <button type="button" @click="refresh">刷新列表</button>
          <button :disabled="!mapping || !positive || positive === negative">使用此工作流</button>
        </div>
      </fieldset>
      <p v-if="!loading && !paths.length && !error">ComfyUI 工作流目录中没有可选的 JSON 文件。</p>
      <p v-if="error" role="alert">{{ error }}</p>
    </form>
  </details>
</template>

<style scoped>
.image-workflow-form fieldset { border: 0; padding: 0; margin: 0; display: grid; gap: .6rem; min-width: 0; }
.image-workflow-form label { display: grid; gap: .25rem; }
.image-workflow-form select { width: 100%; min-width: 0; }
.actions { display: flex; flex-wrap: wrap; gap: .5rem; }
</style>
