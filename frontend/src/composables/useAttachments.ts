import { ref } from 'vue'
import { api, ApiError } from './useApi'

export type Attachment = { name: string; bytes: number; kind?: string }

const uploadErrors: Partial<Record<number, string>> = {
  403: '添付の送信が拒否されました。',
  413: 'ファイルがアップロード可能なサイズを超えています。',
  502: '添付先に接続できません。時間をおいて再度お試しください。',
  503: '添付の実行環境を利用できません。時間をおいて再度お試しください。',
  504: '添付先からの応答がタイムアウトしました。時間をおいて再度お試しください。',
}

export async function uploadAttachment(projectId: string, file: File): Promise<Attachment> {
  if (file.size > 4 * 1024 * 1024) throw new Error('1ファイルは4MiBまでです。')
  const content = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onerror = () => reject(new Error('ファイルを読み取れませんでした。'))
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] ?? '')
    reader.readAsDataURL(file)
  })
  const response = await fetch(`/api/projects/${projectId}/attachments`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: file.name, content }),
  })
  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const message = typeof data?.error === 'string' && data.error
      ? data.error
      : uploadErrors[response.status] ?? '添付できませんでした。'
    throw new ApiError(`${message} (HTTP ${response.status})`, response.status)
  }
  if (typeof data?.name !== 'string' || typeof data.bytes !== 'number') {
    throw new ApiError(`添付結果を確認できませんでした。 (HTTP ${response.status})`, response.status)
  }
  return data as Attachment
}

/** 次の依頼に添える資料。送信後はその依頼の履歴へ移る。 */
export function useAttachments(projectId: string) {
  const items = ref<Attachment[]>([]), loading = ref(false), error = ref('')

  async function refresh() {
    try { items.value = (await api<{ attachments: Attachment[] }>(
      `/api/projects/${projectId}/attachments`)).attachments ?? [] }
    catch (e) { error.value = e instanceof Error ? e.message : '添付を取得できません。' }
  }

  async function add(file: File): Promise<Attachment | null> {
    loading.value = true; error.value = ''
    try {
      const data = await uploadAttachment(projectId, file)
      await refresh()
      return data
    } catch (e) {
      error.value = e instanceof Error ? e.message : '添付できませんでした。'
      return null
    }
    finally { loading.value = false }
  }

  async function remove(name: string) {
    loading.value = true; error.value = ''
    try { await api(`/api/projects/${projectId}/attachments/remove`, 'POST', { name }); await refresh() }
    catch (e) { error.value = e instanceof Error ? e.message : '添付を外せませんでした。' }
    finally { loading.value = false }
  }

  return { items, loading, error, refresh, add, remove }
}
