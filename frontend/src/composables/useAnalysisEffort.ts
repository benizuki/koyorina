import { computed, ref, watch, type Ref } from 'vue'

export type ModelChoices = {
  models: string[]
  default: string
  preparing: boolean
  efforts?: Record<string, string[]>
}

export function useAnalysisEffort(model: Ref<string>) {
  const levels = ref<Record<string, string[]>>({})
  const effort = ref('')
  const options = computed(() => {
    const list = levels.value[model.value]
    if (!Array.isArray(list) || !list.length) return []
    return [{ title: 'モデルの既定値', value: '' },
      ...list.map(value => ({ value, title: value.toUpperCase() }))]
  })
  watch([model, levels], () => { effort.value = '' }, { flush: 'sync' })
  function restore(data: ModelChoices, previous?: string | null) {
    levels.value = data.efforts ?? {}
    if (previous && options.value.some(item => item.value === previous)) effort.value = previous
  }
  return { effort, effortItems: options, restore }
}
