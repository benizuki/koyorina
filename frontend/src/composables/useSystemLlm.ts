import { ref } from 'vue'
import { api } from './useApi'
import type { ClaudeModelCandidates, SystemLlm } from '@/types'

export type SystemLlmKind = 'openai-compatible' | 'claude'
export type SystemLlmForm = Pick<SystemLlm, 'enabled' | 'model' | 'label' | 'base_url'
  | 'backend' | 'gcp_project' | 'location'>

/** システム設定の OpenAI互換API。管理者だけ。
 *  APIキーはサーバーから返らない。入れ替えるときだけ api_key を送る。 */
// codex は Codex の共通APIキー（システムだけ。テナントでは変えない）。
export function useSystemLlm(kind: SystemLlmKind | 'codex') {
  const current = ref<SystemLlm>(), loading = ref(false), saving = ref(false), error = ref('')
  const path = `/api/system/llm/${kind}`

  async function refresh() {
    loading.value = true; error.value = ''
    try { current.value = await api<SystemLlm>(path) }
    catch (e) { error.value = e instanceof Error ? e.message : '設定を取得できません。' }
    finally { loading.value = false }
  }

  async function save(input: SystemLlmForm, apiKey: string) {
    saving.value = true; error.value = ''
    try {
      current.value = await api<SystemLlm>(path, 'PUT', { ...input, ...(apiKey ? { api_key: apiKey } : {}) })
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : '設定を保存できません。'
      return false
    } finally { saving.value = false }
  }

  /** Claude のモデルの候補。保存済みの設定で取る。 */
  const claudeModels = () => api<ClaudeModelCandidates>('/api/system/llm/claude/models')

  return { current, loading, saving, error, refresh, save, claudeModels }
}
