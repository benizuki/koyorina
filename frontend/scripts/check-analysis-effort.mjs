import assert from 'node:assert/strict'
import { ref } from 'vue'
import { useAnalysisEffort } from '../src/composables/useAnalysisEffort.ts'

const model = ref('gemini-4-neon')
const { effort, effortItems, restore } = useAnalysisEffort(model)
const choices = { efforts: { 'gemini-4-neon': ['low', 'medium', 'high'], other: ['high'] } }
restore(choices, 'low')
assert.equal(effort.value, 'low')
assert.deepEqual(effortItems.value.map(item => item.value), ['', 'low', 'medium', 'high'])
model.value = 'other'
assert.equal(effort.value, '')
restore(choices, 'low')
assert.equal(effort.value, '')
effort.value = 'high'
model.value = 'unsupported'
assert.equal(effort.value, '')
assert.deepEqual(effortItems.value, [])
model.value = 'gemini-4-neon'
restore({}, 'low')
assert.equal(effort.value, '')
assert.deepEqual(effortItems.value, [])
