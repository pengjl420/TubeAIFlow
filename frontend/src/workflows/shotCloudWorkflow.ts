import fluxKleinWorkflow from '../../../backend/app/integrations/workflows/flux3_klein_image.json'

type Workflow = Record<string, { class_type: string; inputs: Record<string, unknown> }>

function injectText(workflow: Workflow, id: string, value: string) {
  const node = Object.prototype.hasOwnProperty.call(workflow, id) ? workflow[id] : undefined
  const field = node?.class_type === 'PrimitiveStringMultiline' ? 'value' : 'text'
  if (!node || typeof node.class_type !== 'string' || typeof node.inputs?.[field] !== 'string') {
    throw new Error(`节点 ${id} 缺少可替换的字符串 inputs.${field}，请检查 API 工作流和节点 ID。`)
  }
  node.inputs[field] = value
}

export function buildFluxKleinWorkflow(positive: string) {
  const workflow = structuredClone(fluxKleinWorkflow)
  injectText(workflow, '18:17', positive)
  return workflow
}

export function buildCustomWorkflow(json: string, positiveId: string, positive: string, negativeId: string, negative: string) {
  let workflow: Workflow
  try {
    workflow = JSON.parse(json)
  } catch {
    throw new Error('工作流 JSON 无法解析，请从 ComfyUI 导出 API 格式。')
  }
  if (!workflow || typeof workflow !== 'object' || Array.isArray(workflow) || Array.isArray(workflow.nodes)) {
    throw new Error('请选择 ComfyUI 导出的 API 格式 JSON。')
  }
  if (positiveId === negativeId) throw new Error('正向和负向节点必须不同。')
  injectText(workflow, positiveId, positive)
  if (negativeId) injectText(workflow, negativeId, negative)
  return workflow
}
