<script setup lang="ts">
import { ref, watch } from 'vue'
import DOMPurify from 'dompurify'
import { Marked } from 'marked'
import { quoteFlowLabels } from '@/composables/mermaidFlow'
import { renderMarkdown } from '@/composables/useMarkdown'

const props = defineProps<{ text: string }>()
const blocks = ref<{ html?: string; source?: string; url?: string; width?: number; originalSize?: boolean; failed?: boolean }[]>([])
const parser = new Marked()
let serial = 0

watch(() => props.text, (text, _, cleanup) => {
  const current = ++serial
  const urls: string[] = []
  cleanup(() => { serial++; urls.forEach(url => URL.revokeObjectURL(url)) })
  blocks.value = []
  let prose = ''
  function flush() {
    if (prose) blocks.value.push({ html: DOMPurify.sanitize(renderMarkdown(prose),
      { USE_PROFILES: { html: true }, FORBID_TAGS: ['img', 'style', 'form', 'input'] }) })
    prose = ''
  }
  for (const token of parser.lexer(text)) {
    if (token.type === 'code' && /^mermaid(?:\s|$)/i.test(token.lang?.trim() ?? '')) {
      flush()
      blocks.value.push({ source: token.text, failed: !token.text.trim() })
    } else prose += token.raw
  }
  flush()
  const diagrams = blocks.value.filter(b => b.source)
  if (!diagrams.length) return
  const timer = window.setTimeout(async () => {
    for (const [i, block] of diagrams.entries()) {
      if (current !== serial) return
      // ラベル中の改行タグだけを通常の空白に変換し、任意の HTML は許可しない。
      const code = block.source!.replace(/<br\s*\/?>/gi, ' ').trim()
      if (i >= 12 || code.length > 12000 || !/^(flowchart|graph|erDiagram|sequenceDiagram|stateDiagram-v2|classDiagram)\b/.test(code)
          || /%%\{|<|\b(click|href|linkStyle|classDef|style)\s|https?:/i.test(code)) {
        block.failed = true
        continue
      }
      try {
        const { default: mermaid } = await import('mermaid')
        mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', htmlLabels: false,
          flowchart: { htmlLabels: false }, suppressErrorRendering: true, maxEdges: 150 })
        const quoted = quoteFlowLabels(code)
        const input = quoted !== code && !(await mermaid.parse(code, { suppressErrors: true })) ? quoted : code
        const { svg } = await mermaid.render('spec-' + crypto.randomUUID(), input)
        if (current !== serial) return
        // 図はページの DOM に挿入せず、独立した画像として表示する。
        const box = svg.match(/viewBox="[^"]+"/)?.[0].slice(9, -1).split(/\s+/).map(Number)
        if (box?.[2] && box[2] > 0) block.width = Math.ceil(box[2])
        const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }))
        urls.push(url)
        block.url = url
      } catch { block.failed = true }
    }
  }, 300)
  cleanup(() => window.clearTimeout(timer))
}, { immediate: true })
</script>

<template>
  <article class="document">
    <template v-for="(block, i) in blocks" :key="i">
      <div v-if="block.html" v-html="block.html" />
      <figure v-else-if="block.url && !block.failed">
        <div class="diagram">
          <img :src="block.url" :width="block.width" :class="{ original: block.originalSize }"
            :alt="'仕様図 ' + (i + 1)" @error="block.failed = true" />
        </div>
        <figcaption>
          <v-btn size="small" variant="text" :prepend-icon="block.originalSize ? 'mdi-fit-to-screen-outline' : 'mdi-magnify-plus-outline'"
            @click="block.originalSize = !block.originalSize">{{ block.originalSize ? '幅に合わせる' : '原寸で表示' }}</v-btn>
          <details><summary>Mermaidの記述</summary><pre>{{ block.source }}</pre></details>
        </figcaption>
      </figure>
      <template v-else-if="block.failed">
        <p class="tip tip--warn">図を表示できないため、記述を表示しています。</p>
        <pre>{{ block.source }}</pre>
      </template>
      <p v-else class="meta-text">図を作成中…</p>
    </template>
  </article>
</template>

<style scoped>
.document { overflow-wrap: anywhere; min-width: 0; line-height: var(--lh-relaxed); }
.document :deep(:is(h1,h2,h3,h4)) { margin-block: var(--sp-5) var(--sp-2); }
.document :deep(:is(ul,ol)) { padding-inline-start: var(--sp-6); }
.document :deep(table) { display: block; overflow-x: auto; border-collapse: collapse; }
.document :deep(:is(th,td)) { border: 1px solid var(--border-default); padding: var(--sp-2) var(--sp-4); text-align: start; }
.document :deep(th), .document :deep(pre) { background: var(--surface-muted); }
.document :deep(pre), .diagram { padding: var(--sp-4); overflow: auto; margin-block: var(--sp-3); }
.diagram { background: white; border-radius: var(--radius-md); }
.diagram img { display: block; margin: auto; max-width: 100%; height: auto; }
.diagram img.original { max-width: none; }
figcaption { display: flex; align-items: baseline; gap: var(--sp-3); flex-wrap: wrap; }
figcaption details { min-width: 0; max-width: 100%; font-size: 0.875rem; }
summary { cursor: pointer; }
</style>
