import { describe, expect, it } from 'vitest'
import { buildCustomWorkflow } from './shotCloudWorkflow'

describe('shot cloud workflow', () => {
  it('supports primitive value and direct text inputs in a custom workflow', () => {
    const json = JSON.stringify({
      '1': { class_type: 'PrimitiveStringMultiline', inputs: { value: 'original' } },
      '2': { class_type: 'CLIPTextEncode', inputs: { text: 'original' } },
      '3': { class_type: 'CLIPTextEncode', inputs: { text: ['1', 0] } },
    })
    const workflow = buildCustomWorkflow(json, '1', '正向', '2', '负向')
    expect(workflow['1'].inputs.value).toBe('正向')
    expect(workflow['2'].inputs.text).toBe('负向')
    expect(() => buildCustomWorkflow(json, '3', '正向', '', '')).toThrow('inputs.text')
  })

  it('rejects editor-format workflows before submission', () => {
    expect(() => buildCustomWorkflow('{"nodes":[]}', '1', '正向', '', '')).toThrow('API 格式')
  })
})
