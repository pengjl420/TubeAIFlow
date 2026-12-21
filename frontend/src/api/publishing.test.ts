import { expect, it } from 'vitest'
import { timestamp, description, type Kit } from './publishing'
import { PROMPT_ROLE_DEFAULTS } from '../utils/channelOptions'

it('formats SRT anchors without rounding or losing the hour', () => {
  expect([0,64830,3599999,3600000].map(timestamp)).toEqual(['00:00','01:04','59:59','1:00:00'])
  expect(description({ description:'Intro', subscribe_cta:'Join', disclaimer:'Note',
    chapters:[{cue_order:1,start_ms:0,title:'Opening'}] } as Kit)).toBe('Intro\n\nJoin\n\n00:00 Opening\n\nNote')
})
it('keeps image generation dependent on the concept alone', () => {
  expect(PROMPT_ROLE_DEFAULTS.publish_kit.output_contract).toBe('publish_kit_json')
  expect(PROMPT_ROLE_DEFAULTS.thumbnail_gen.required_inputs).toEqual(['thumbnail_concept'])
})
