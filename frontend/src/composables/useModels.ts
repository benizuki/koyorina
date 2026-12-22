import { onUnmounted, ref } from 'vue'
import type { GenerationRoles, ModelRole } from '@/types'
import { api } from './useApi'

/** 選べるモデル。本人のCodex接続から取得する。 */
export interface GeneratorModel {
  id: string; label: string; description: string; provider: 'codex' | 'gemini' | 'openai_compatible' | 'claude'
  efforts: string[]; default_effort: string; is_default: boolean
}

/**
 * Codexの選択肢の状態。preparing は本人用の実行環境が起動中で、数十秒で選べるようになる。
 * unavailable は取得の失敗、disabled はこの利用者のCodex利用がオフ。
 */
export type CodexStatus = 'ready' | 'preparing' | 'disconnected' | 'unavailable' | 'disabled' | null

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
  // loading は問い合わせ中、retrying は自動で取り直す予定があること、failed は一覧全体の取得の失敗。
  const loading = ref(false), retrying = ref(false), failed = ref(false)
  // 起動中と一時的な失敗は、この間隔と長さで取り直す。1回の応答が遅いことがあるので、回数では数えない。
  const RETRY_MS = 5000, RETRY_FOR_MS = 120_000
  let retry: ReturnType<typeof setTimeout> | undefined

  let sequence = 0
  onUnmounted(() => { sequence++; clearTimeout(retry) })
  /** tenantId を渡すと、そのテナントの生成AIの設定（無ければシステムの既定）で選択肢を出す。 */
  async function refresh(tenantId?: string | null, until = Date.now() + RETRY_FOR_MS) {
    const request = ++sequence
    clearTimeout(retry)
    loading.value = true
    try {
      const query = tenantId ? `?tenant_id=${encodeURIComponent(tenantId)}` : ''
      const result = await api<{ models: GeneratorModel[], roles?: GenerationRoles, automatic?: boolean, codex_status?: CodexStatus, codex_cached?: boolean }>(`/api/codex/models${query}`)
      if (request !== sequence) return
      automatic.value = !!result.automatic
      roles.value = result.roles
      models.value = result.models
      codexStatus.value = result.codex_status ?? null
      codexCached.value = !!result.codex_cached
      failed.value = false
      // 選択肢の変化を見る側が判断に使うので、同じ更新の中で決めておく。
      retrying.value = (codexStatus.value === 'preparing' || codexStatus.value === 'unavailable') && Date.now() < until
    } catch {
      if (request !== sequence) return
      models.value = []; roles.value = undefined; codexStatus.value = null; codexCached.value = false
      failed.value = true
      retrying.value = false
    }
    loaded.value = true
    loading.value = false
    if (retrying.value) retry = setTimeout(() => refresh(tenantId, until), RETRY_MS)
  }
  return { models, roles, automatic, loaded, codexStatus, codexCached, loading, retrying, failed, refresh }
}
