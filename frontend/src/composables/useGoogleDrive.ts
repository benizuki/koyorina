import { ref } from 'vue'
import { api } from './useApi'
import type { SystemGoogleDrive, TenantGoogleDrive, TenantGoogleDriveInput } from '@/types'

/** Googleドライブ連携の設定。システム管理者はクライアントを、テナント管理者は有効/無効を扱う。
 *  シークレットはサーバーから返らない。入れ替えるときだけ client_secret を送り、送らなければ前の値が残る。 */
export function useSystemGoogleDrive() {
  const current = ref<SystemGoogleDrive>(), loading = ref(false), saving = ref(false), error = ref('')
  const path = '/api/system/google-drive'

  async function refresh() {
    loading.value = true; error.value = ''
    try { current.value = await api<SystemGoogleDrive>(path) }
    catch (e) { error.value = e instanceof Error ? e.message : '設定を取得できません。' }
    finally { loading.value = false }
  }

  async function save(input: Pick<SystemGoogleDrive, 'enabled' | 'client_id' | 'picker_api_key' | 'project_number'>,
    secret: string) {
    saving.value = true; error.value = ''
    try {
      current.value = await api<SystemGoogleDrive>(path, 'PUT', { ...input, ...(secret ? { client_secret: secret } : {}) })
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : '設定を保存できません。'
      return false
    } finally { saving.value = false }
  }

  return { current, loading, saving, error, refresh, save }
}

export function useTenantGoogleDrive(tenantId: string) {
  const current = ref<TenantGoogleDrive>(), loading = ref(false), saving = ref(false), error = ref('')
  const path = `/api/tenants/${tenantId}/google-drive`

  async function refresh() {
    loading.value = true; error.value = ''
    try { current.value = await api<TenantGoogleDrive>(path) }
    catch (e) { error.value = e instanceof Error ? e.message : '設定を取得できません。' }
    finally { loading.value = false }
  }

  /** secret は、入れ替えるときだけ送る。送らなければ前の値が残る。 */
  async function save(input: TenantGoogleDriveInput, secret = '') {
    saving.value = true; error.value = ''
    try {
      current.value = await api<TenantGoogleDrive>(path, 'PUT', { ...input, ...(secret ? { client_secret: secret } : {}) })
      return true
    }
    catch (e) { error.value = e instanceof Error ? e.message : '設定を保存できません。'; return false }
    finally { saving.value = false }
  }

  return { current, loading, saving, error, refresh, save }
}
