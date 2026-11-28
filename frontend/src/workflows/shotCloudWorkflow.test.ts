import { describe, expect, it } from 'vitest'
import original from '../../../backend/app/integrations/workflows/flux3_klein_image.json'
import { buildCustomWorkflow, buildFluxKleinWorkflow } from './shotCloudWorkflow'

describe('shot cloud workflow', () => {
  it('replaces only the FLUX preset prompt and preserves the linked encoder and test settings', () => {
    const expected = structuredClone(original)
    expected['18:17'].inputs.value = '全片风格\n\n当前镜头'
    expect(buildFluxKleinWorkflow(expected['18:17'].inputs.value)).toEqual(expected)
    expect(buildFluxKleinWorkflow('第二个镜头')['18:17'].inputs.value).toBe('第二个镜头')
    expect(original['18:17'].inputs.value).not.toBe('第二个镜头')
  })

  it('supports primitive value and direct text inputs in a custom workflow', () => {
    const workflow = buildCustomWorkflow(JSON.stringify(original), '18:17', '正向', '18:5', '负向')
    expect(workflow['18:17'].inputs.value).toBe('正向')
    expect(workflow['18:5'].inputs.text).toBe('负向')
    expect(() => buildCustomWorkflow(JSON.stringify(original), '18:4', '正向', '', '')).toThrow('inputs.text')
  })

  it('rejects editor-format workflows before submission', () => {
    expect(() => buildCustomWorkflow('{"nodes":[]}', '18:17', '正向', '', '')).toThrow('API 格式')
  })
})
