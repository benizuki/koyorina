// node --experimental-strip-types --test scripts/test-attachments.mjs
import assert from 'node:assert/strict'
import test from 'node:test'
import { createApp } from 'vue'
import { attachmentDrafts, useAttachments } from '../src/composables/useAttachments.ts'

test('添付と削除はローカルのみ。送信失敗時は再試行でき、受付後にだけ消える', async t => {
  const app = createApp({})
  app.provide(attachmentDrafts, new Map())
  const open = id => app.runWithContext(() => useAttachments(id))
  const draft = open('a')
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('unexpected fetch'))
  let reads = 0
  globalThis.FileReader = class {
    async readAsDataURL(file) {
      reads++
      this.result = 'data:;base64,' + Buffer.from(await file.arrayBuffer()).toString('base64')
      this.onload()
    }
  }
  t.after(() => { delete globalThis.FileReader })

  assert.ok(draft.add(new File(['abc'], 'a.txt')))
  assert.ok(draft.add(new File(['def'], 'b.txt')))
  draft.remove('b.txt')
  assert.equal(reads, 0)
  assert.equal(fetch.mock.callCount(), 0)
  assert.equal(open('b').items.value.length, 0)
  assert.equal(open('a').items.value.length, 1)

  const failed = draft.submit(async files => {
    assert.deepEqual(files, [{ name: 'a.txt', content: 'YWJj' }])
    return false
  })
  assert.equal(await draft.submit(() => assert.fail('duplicate submission')), false)
  assert.equal(await failed, false)
  assert.equal(draft.error.value, '')
  assert.equal(draft.items.value.length, 1)
  assert.ok(await draft.submit(async files => files.length === 1))
  assert.equal(open('a').items.value.length, 0)
})
