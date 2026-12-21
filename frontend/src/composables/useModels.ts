import { onUnmounted, ref } from 'vue'
import type { GenerationRoles, ModelRole } from '@/types'
import { api } from './useApi'

/** 選べるモデル。本人のCodex接続から取得する。 */
export interface GeneratorModel {
  id: string; label: string; description: string; provider: 'codex' | 'gemini' | 'openai_compatible' | 'claude'
  efforts: string[]; default_effort: string; is_default: boolean
}

/** Codexの選択肢の状態。preparing は本人用の実行環境が起動中で、数十秒で選べるようになる。 */
export type CodexStatus = 'ready' | 'preparing' | 'disconnected' | 'unavailable' | null

export function modelRole(m: GeneratorModel): ModelRole {
  const model = m.provider === 'openai_compatible' ? m.id.replace(/^openai-compatible-/, '') : m.id
  return { provider: m.provider, model }
}

export function useModels() {
  const automatic = ref(false)
  const roles = ref<GenerationRoles>()
  const models = ref<GeneratorModel[]>([]), loaded = ref(false), codexStatus = ref<CodexStatus>(null)
  // Codexの一覧が、起動を待たずに出した前回のものか。
  const codexCached = ref(false)
  // 起動を待って取り直す間隔と回数（約2分）。それでも準備中なら、次に画面を開いたときに取り直す。
  const RETRY_MS = 5000, RETRIES = 24
  let retry: ReturnType<typeof setTimeout> | undefined

  let sequence = 0
  onUnmounted(() => { sequence++; clearTimeout(retry) })
  /** tenantId を渡すと、そのテナントの生成AIの設定（無ければシステムの既定）で選択肢を出す。 */
  async function refresh(tenantId?: string | null, attempt = 0) {
    const request = ++sequence
    clearTimeout(retry)
    try {
      const query = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : ''
      const result = await api<{ models: GeneratorModel[], roles?: GenerationRoles, automatic?: boolean, codex_status?: CodexStatus, codex_cached?: boolean }>(`/api/codex/models${query}`)
      if (request !== sequence) return
      automatic.value = !!result.automatic
      roles.value = result.roles
      models.value = result.models
      codexStatus.value = result.codex_status ?? null
      codexCached.value = !!result.codex_cached
    } catch { if (request !== sequence) return; models.value = []; roles.value = undefined; codexStatus.value = null; codexCached.value = false }
    loaded.value = true
    if (codexStatus.value === 'preparing' && attempt < RETRIES) {
      retry = setTimeout(() => refresh(tenantId, attempt + 1), RETRY_MS)
    }
  }
  return { models, roles, automatic, loaded, codexStatus, codexCached, refresh }
}
