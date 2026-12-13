<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { highlight } from '@/composables/useHighlight'

const props = defineProps<{
  path: string; text: string; start?: number
  focus?: { start: number; end: number }
  links?: Record<string, string>
  position?: { top: number; left: number }
}>()
const emit = defineEmits<{ open: [name: string] }>()
const pane = ref<HTMLElement>()
const content = ref<HTMLElement>()
defineExpose({ top: () => pane.value?.scrollTop, left: () => pane.value?.scrollLeft })
const mark = computed(() => {
  if (!props.focus) return {}
  const first = props.start ?? 1
  return {
    '--from': (props.focus.start - first) + 'lh',
    '--to': (props.focus.end - first + 1) + 'lh',
  }
})

// highlight.js がエスケープ済みのテキストだけをリンクにする。属性や文字列は対象外。
function linkCalls(root: HTMLElement, links: Record<string, string>) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  while (walker.nextNode()) nodes.push(walker.currentNode as Text)
  // Highlighting can split module.fn across several spans.
  let offset = 0
  for (const node of nodes) {
    const start = offset
    offset += node.data.length
    if (node.parentElement?.closest('.hljs-string, .hljs-comment, .hljs-attr')) continue
    const fragment = document.createDocumentFragment()
    let cursor = 0
    for (const match of node.data.matchAll(/\b[A-Za-z_]\w*\b/g)) {
      const word = match[0]
      const at = start + (match.index ?? 0)
      const prefix = props.path.endsWith('.py') && props.text[at - 1] === '.'
        ? props.text.slice(Math.max(0, at - 4000), at).match(/[\w.]+$/)?.[0] ?? '' : ''
      const name = prefix + word
      if (!Object.prototype.hasOwnProperty.call(links, name)) continue
      const button = document.createElement('button')
      button.type = 'button'
      button.textContent = word
      button.title = name + ' の定義を開く'
      button.addEventListener('click', () => emit('open', name))
      fragment.append(node.data.slice(cursor, match.index), button)
      cursor = (match.index ?? 0) + word.length
    }
    if (cursor) {
      fragment.append(node.data.slice(cursor))
      node.replaceWith(fragment)
    }
  }
}

onMounted(() => {
  if (content.value && props.links) linkCalls(content.value, props.links)
  const el = pane.value
  if (!el) return
  if (props.position) el.scrollTo(props.position.left, props.position.top)
  else if (props.focus && content.value) {
    const height = parseFloat(getComputedStyle(content.value).lineHeight)
    const offset = (props.focus.start - (props.start ?? 1)) * height
    if (offset + height * 2 > el.clientHeight) el.scrollTop = offset - height * 2
  }
})
const numbers = computed(() => props.text.split('\n').map((_, i) => (props.start ?? 1) + i).join('\n'))
const colored = computed(() => highlight(props.path, props.text, props.start !== undefined))
</script>

<template>
  <div ref="pane" class="code" :class="{ marked: focus }" :style="mark">
    <pre class="numbers">{{ numbers }}</pre>
    <pre class="text"><code ref="content" v-html="colored" /></pre>
  </div>
</template>

<style scoped>
.code { display: flex; gap: var(--sp-3); flex: 1; min-height: 0; overflow: auto;
  background: var(--surface-subtle); border-radius: var(--radius-md); padding: var(--sp-3); }
.numbers { color: var(--ink-4); text-align: right; user-select: none;
  border-right: 1px solid var(--border-default); padding-right: var(--sp-3); }
.marked pre { background: linear-gradient(to bottom, transparent var(--from), var(--surface-accent) var(--from),
  var(--surface-accent) var(--to), transparent var(--to)); height: max-content; }
.marked .text { min-width: max-content; }
.text :deep(button) { color: var(--syntax-function); text-decoration: underline; text-underline-offset: 0.2em;
  font: inherit; vertical-align: baseline; padding: 0; cursor: pointer; }
.text :deep(button:hover) { background: var(--surface-accent); }
.text { flex: 1; color: var(--ink-1); }
.text code { font: inherit; tab-size: 2; }
pre { font-family: var(--font-mono); font-size: var(--fs-sm);
  line-height: 1.6; margin: 0; white-space: pre; }
</style>
