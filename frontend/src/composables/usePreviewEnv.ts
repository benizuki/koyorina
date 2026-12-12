import { computed, ref } from 'vue'
import { api } from './useApi'

/** プレビューへ渡す環境変数。
 *
 *  secret の項目はサーバーから値が返らない（configured で設定済みかだけ分かる）。
 *  入れ替えるときだけ value を送り、触らない項目は value を省いて送り返す。
 */
export interface EnvEntry {
  name: string; value: string | null; secret: boolean; configured: boolean
  // テナントの設定（生成アプリ用のGemini）から受け継いだ項目。保存の対象ではない。
  inherited?: boolean; overridden?: boolean
}

export function usePreviewEnv(projectId: string) {
  const entries = ref<EnvEntry[]>([]), inherited = ref<EnvEntry[]>([])
  const loading = ref(false), saving = ref(false)
  const error = ref(''), saved = ref(false)
  const path = `/api/projects/${projectId}/preview/env`

  const stored = ref<EnvEntry[]>([])
  const ready = ref(false)
  const effective = computed(() => {
    const values = new Map<string, EnvEntry>()
    for (const entry of stored.value.filter(e => e.inherited)) values.set(entry.name, entry)
    for (const entry of stored.value.filter(e => !e.inherited)) {
      values.set(entry.name, { ...entry, secret: entry.secret || !!values.get(entry.name)?.secret })
    }
    return [...values.values()]
  })

  async function refresh() {
    loading.value = true; ready.value = false; error.value = ''
    try { stored.value = (await api<{ entries: EnvEntry[] }>(path)).entries; ready.value = true }
    catch (e) { error.value = e instanceof Error ? e.message : '環境変数を取得できません。' }
    finally { loading.value = false }
  }

  function beginEdit() {
    error.value = ''; saved.value = false
    inherited.value = stored.value.filter(entry => entry.inherited)
    entries.value = stored.value.filter(entry => !entry.inherited).map(entry => ({ ...entry }))
  }

  function add() {
    entries.value = [...entries.value, { name: '', value: '', secret: false, configured: false }]
  }
  function remove(index: number) {
    entries.value = entries.value.filter((_, i) => i !== index)
  }
  const needsPublicValue = computed(() => entries.value.some(entry =>
    !entry.secret && !entry.value && stored.value.some(old =>
      !old.inherited && old.name === entry.name && old.secret && old.configured)))
  function setSecret(index: number, secret: boolean) {
    const entry = entries.value[index]
    entry.secret = secret
    // A redacted value must be re-entered before saving it as public.
    if (entry.value === null) entry.value = ''
    entry.configured = secret && stored.value.some(old =>
      !old.inherited && old.name === entry.name && old.secret && old.configured)
  }

  async function save() {
    saving.value = true; error.value = ''; saved.value = false
    const secretDefaults = new Set(inherited.value.filter(entry => entry.secret).map(entry => entry.name))
    const payload = entries.value.map(entry => (
      // 設定済みの秘密を空のまま送ると「消す」意味になってしまう。値を省いて前の値を残す。
      entry.secret && entry.configured && !entry.value
        ? { name: entry.name, secret: true }
        : { name: entry.name, value: entry.value ?? '', secret: entry.secret || secretDefaults.has(entry.name) }))
    try {
      const body = await api<{ entries: EnvEntry[] }>(path, 'PUT', { entries: payload })
      stored.value = body.entries
      saved.value = true
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : '環境変数を保存できません。'
      return false
    } finally { saving.value = false }
  }

  return { entries, inherited, effective, ready, needsPublicValue, beginEdit, loading, saving, error, saved, refresh, add, remove, setSecret, save }
}
