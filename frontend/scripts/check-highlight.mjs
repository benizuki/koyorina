// Node 22.18+ で node scripts/check-highlight.mjs
import assert from 'node:assert/strict'
import { highlight } from '../src/composables/useHighlight.ts'

const script = 'try { await save() } catch (error) {}'
const html = '<button @click="save">保存</button>'
const vue = `<template>${html}</template><script setup lang="ts">interface Form {}\n${script}</script>`
const full = highlight('App.vue', vue)
assert.match(full, /hljs-keyword">interface</)
for (const code of [full, highlight('App.vue', script, true), highlight('index.html', script, true)]) {
  for (const keyword of ['try', 'await', 'catch']) assert.ok(code.includes(`hljs-keyword">${keyword}<`))
}
for (const code of [full, highlight('App.vue', html, true)]) {
  assert.match(code, /hljs-name">button</)
  assert.match(code, /hljs-attr">click</)
}
assert.match(highlight('main.py', 'async def test(): pass'), /hljs-keyword">def</)
for (const path of ['index.html', 'App.vue', 'other.txt', 'example.py']) {
  assert.doesNotMatch(highlight(path, '<img src=x onerror="alert(1)">'), /<img/)
}
