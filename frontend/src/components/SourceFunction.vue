<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { SourceCall, SourceDefinition, SourceFlowStep } from '@/types'
import SourceCode from './SourceCode.vue'

const props = defineProps<{
  step: SourceFlowStep
  definitions?: Record<string, SourceDefinition>
  sources?: Record<string, string>
  compact?: boolean
  entry?: SourceCall
}>()
const emit = defineEmits<{ returned: [] }>()
const origin = ref<SourceCall>()
const history = ref<{ target: string; whole: boolean; top: number; left: number }[]>([])
const whole = ref(false)
const position = ref<{ top: number; left: number }>()
const viewer = ref<InstanceType<typeof SourceCode>>()
const target = computed(() => history.value[history.value.length - 1]?.target ?? props.step.definition)
const fn = computed(() => target.value ? props.definitions?.[target.value] : undefined)
const links = computed(() => ({ ...fn.value?.calls, ...fn.value?.references }))
const path = computed(() => fn.value?.path ?? props.step.path)
const range = computed(() => fn.value ?? props.step)
const focus = computed(() => history.value.length ? undefined : origin.value ? { start: origin.value.line, end: origin.value.end } : props.step)
const code = computed(() => {
  if (fn.value?.code) return fn.value.code
  const source = props.sources?.[path.value] ?? ''
  return whole.value ? source : source.split('\n').slice(range.value.start - 1, range.value.end).join('\n')
})
function open(name: string) {
  const key = links.value[name]
  if (!key || !props.definitions?.[key]) return
  history.value.push({ target: key, whole: whole.value, top: viewer.value?.top() ?? 0, left: viewer.value?.left() ?? 0 })
  whole.value = false
  position.value = undefined
}
function back() {
  const last = history.value.pop()
  if (last) {
    whole.value = last.whole
    position.value = last
    if (!history.value.length && props.entry) {
      position.value = undefined
      emit('returned')
    }
  }
}
watch([() => props.step, () => props.entry], ([step, entry], [previous, oldEntry]) => {
  if (previous === step && oldEntry && !entry && !history.value.length) return
  origin.value = entry
  history.value = []
  whole.value = false
  position.value = undefined
  if (entry) open(entry.name)
}, { immediate: true })
</script>

<template>
  <div class="function-view">
    <div class="d-flex align-center flex-wrap ga-1">
      <v-btn v-if="history.length" variant="tonal" size="small" prepend-icon="mdi-arrow-left" @click="back">呼び出し元に戻る</v-btn>
      <strong v-if="fn">{{ fn.name }}{{ fn.constant ? '（URL定数）' : '()' }}</strong>
      <small>{{ path }} （{{ range.start }}〜{{ range.end }}行）</small>
      <v-btn v-if="sources" variant="text" size="small" color="primary" @click="position = undefined; whole = !whole">
        {{ whole ? (fn ? '定義に戻る' : '該当行に戻る') : 'ファイル全体' }}
      </v-btn>
    </div>
    <p v-if="fn?.constant">送り先　<code>{{ fn.output.split('?')[0] }}</code></p>
    <details v-else-if="fn" :open="!compact">
      <summary>引数と戻り値</summary>
      <div>受け取るもの　{{ fn.inputs }}</div>
      <div>返すもの　{{ fn.output }}</div>
    </details>
    <div v-if="fn?.sites?.length && history.length" class="nested">
      <small>この関数からの呼び出し</small>
      <button v-for="(site, n) in fn.sites" :key="n" type="button" @click="open(site.name)">
        {{ site.name }}() · {{ site.line }}行目
      </button>
    </div>
    <small v-else-if="fn && Object.keys(links).length">下線のある関数名や定数名を押すと定義を開きます。</small>
    <SourceCode ref="viewer" :key="path + '-' + range.start + '-' + whole + '-' + history.length"
      :path="path" :text="code" :start="whole ? undefined : range.start" :focus="focus"
      :links="links" :position="position" @open="open" />
  </div>
</template>

<style scoped>
.function-view { display: flex; flex: 1 0 auto; min-height: 14rem; flex-direction: column; gap: var(--sp-1); }
.function-view :deep(.code) { flex-basis: 0; }
small, details { font-size: var(--fs-xs); color: var(--ink-3); }
.nested { display: flex; flex-wrap: wrap; gap: var(--sp-2); align-items: center; max-height: 6rem; overflow: auto; }
.nested button { color: var(--text-brand); text-decoration: underline; }
summary { cursor: pointer; font-weight: var(--fw-medium); }
</style>
