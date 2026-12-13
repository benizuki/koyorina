import { computed, onScopeDispose, ref, watch } from 'vue'
import { useAnalysisEffort, type ModelChoices } from './useAnalysisEffort'
import type { AIProvider, AnalysisChoice } from '@/types'
import { api } from './useApi'

export const providerNames: Record<AIProvider, string> = {
  codex: 'Codex', gemini: 'Gemini', claude: 'Claude', antigravity: 'Antigravity', openai_compatible: 'OpenAI互換API',
}
type Job = { feature?: number | null; status: 'running' | 'failed' | 'done'; id: string; completed: number; total: number
  provider: AIProvider; model: string; error?: string }
type Status = { job: Job | null; preferred: AIProvider | null; providers: AIProvider[] }

export function useStructure(props: { projectId: string; revision: number; readonly: boolean }, reload: () => void) {
  const status = ref<Status>()
  const open = ref(false)
  const previous = ref<AnalysisChoice>()
  function chooseAI(last?: AnalysisChoice) {
    previous.value = last
    const current = status.value
    provider.value = current?.providers.find(p => p === last?.provider)
      ?? current?.providers.find(p => p === current.preferred) ?? current?.providers[0]
    open.value = true
  }
  const error = ref('')
  const provider = ref<AIProvider>()
  const model = ref('')
  const { effort, effortItems, restore } = useAnalysisEffort(model)
  const models = ref<{ title: string; value: string }[]>([])
  const loading = ref(false), starting = ref(false), retry = ref(0)
  const warning = ref('')
  const job = computed(() => status.value?.job)
  const running = computed(() => starting.value || job.value?.status === 'running')
  const items = computed(() => status.value?.providers.map(value => ({
    value, title: providerNames[value] + (value === status.value?.preferred ? '（既定）' : ''),
  })) ?? [])
  let timer: number | undefined
  let version = 0
  function stop() {
    version++
    window.clearTimeout(timer)
  }
  async function poll() {
    stop()
    if (props.readonly) return
    const id = version
    try {
      const next = await api<Status>(`/api/projects/${props.projectId}/structure`)
      if (version !== id) return
      const wasRunning = job.value?.status === 'running'
      status.value = next
      error.value = ''
      if (!provider.value || !next.providers.includes(provider.value)) {
        provider.value = next.providers.find(p => open.value && p === previous.value?.provider)
          ?? next.providers.find(p => p === next.preferred) ?? next.providers[0]
      }
      if (next.job?.status === 'running') timer = window.setTimeout(poll, 3000)
      else if (wasRunning && next.job?.status === 'done') reload()
    } catch (e) {
      if (version === id) error.value = (e as Error).message
    }
  }
  watch([() => props.projectId, () => props.readonly], () => {
    status.value = undefined
    open.value = false
    provider.value = undefined
    void poll()
  }, { immediate: true })
  onScopeDispose(stop)

  watch([open, provider, retry], ([visible, ai], _, onCleanup) => {
    effort.value = ''
    model.value = ''
    models.value = [{ title: 'AIの既定モデル', value: '' }]
    warning.value = ''
    if (!visible || !ai) return
    loading.value = true
    let cancelled = false, wait: number | undefined
    onCleanup(() => { cancelled = true; window.clearTimeout(wait) })
    async function load(attempt = 0) {
      try {
        const data = await api<ModelChoices>(`/api/projects/${props.projectId}/spec/models?provider=${ai}`)
        if (cancelled) return
        if (data.preparing && attempt < 10) {
          wait = window.setTimeout(() => void load(attempt + 1), 3000)
          return
        }
        if (data.preparing) warning.value = 'モデル一覧を準備しています。'
        models.value.push(...data.models.map(value => ({ value, title: value })))
        const last = previous.value
        if (last && last.provider === ai && (!last.model || data.models.includes(last.model))) {
          model.value = last.model
        } else {
          model.value = data.default
          if (last?.provider === ai && !warning.value) warning.value = '前回のモデルは一覧にありません。今回のモデルを確認してください。'
        }
        restore(data, last && last.provider === ai && last.model === model.value ? last.effort : '')
      } catch (e) {
        if (!cancelled) warning.value = (e as Error).message
      }
      if (!cancelled) loading.value = false
    }
    void load()
  })

  async function start(hash: string, feature?: number) {
    if (!status.value || !provider.value || loading.value || running.value) return
    const id = version
    starting.value = true
    error.value = ''
    try {
      const next = await api<Job>(`/api/projects/${props.projectId}/structure`, 'POST',
        { revision: props.revision, provider: provider.value, model: model.value, effort: effort.value, hash, feature })
      if (id !== version) return
      status.value.job = next
      open.value = false
      void poll()
    } catch (e) {
      if (id === version) error.value = (e as Error).message
    } finally { starting.value = false }
  }
  return { open, chooseAI, error, provider, model, models, effort, effortItems, loading, retry, warning, job, running, items, poll, start }
}
