import { ref } from 'vue'

/** Googleドライブ連携の画面側。fetch はこの composable の中だけに書く。
 *
 *  Googleのトークンも、DriveのファイルIDも、この画面には届かない。届くのは、指定（selection）と、
 *  フォルダ配下の参照（ref）だけ。Googleへの同意は、Koyorina が出すポップアップで行う。
 */
export interface DriveSelection {
  id: string; name: string; mime_type: string; is_folder: boolean; created_at: string; expires_at: string
}
export interface DriveItem { ref: string; name: string; mime_type: string; is_folder: boolean; size: number | null }
interface DriveConnection { connected: boolean; connect_url: string }
interface ApiFailure { error?: string; needs_consent?: boolean }

class DriveRequestError extends Error {
  constructor(message: string, readonly needsConsent = false) { super(message) }
}

const api = (path: string) => `${import.meta.env.BASE_URL}api/drive${path}`

async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await fetch(api(path), {
    method, credentials: 'same-origin',
    ...(body === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  const data = await response.json().catch(() => ({})) as T & ApiFailure
  if (!response.ok) throw new DriveRequestError(data.error || 'Googleドライブの処理に失敗しました。', !!data.needs_consent)
  return data
}

export function useDriveFiles() {
  const selections = ref<DriveSelection[]>([])
  const loading = ref(false), error = ref('')

  async function guarded<T>(work: () => Promise<T>): Promise<T | undefined> {
    loading.value = true; error.value = ''
    try { return await work() }
    catch (e) { error.value = e instanceof Error ? e.message : 'Googleドライブの処理に失敗しました。' }
    finally { loading.value = false }
  }

  async function refresh() {
    const data = await guarded(() => request<{ selections: DriveSelection[] }>('/selections'))
    if (data) selections.value = data.selections
  }

  /** Koyorina のポップアップを開き、結果の知らせを待つ。閉じられたら undefined。
   *
   *  ポップアップは、押した操作の中ですぐ開く（通信を待ってから開くとブラウザに止められる）。
   *  知らせは、開いたURLのオリジンから、開いたウィンドウが送ったものだけを信じる。 */
  async function throughPopup(getUrl: () => Promise<string>): Promise<string | undefined> {
    const popup = window.open('about:blank', 'koyorina-drive', 'width=560,height=720')
    if (!popup) throw new DriveRequestError('ポップアップがブロックされています。許可してからやり直してください。')
    let url: string
    try { url = await getUrl() } catch (e) { popup.close(); throw e }
    if (!url) { popup.close(); return 'koyorina.drive.connected' }
    const origin = new URL(url).origin
    return new Promise(resolve => {
      const finish = (kind?: string) => {
        window.removeEventListener('message', onMessage); window.clearInterval(timer); resolve(kind)
      }
      const onMessage = (event: MessageEvent) => {
        if (event.origin !== origin || event.source !== popup) return
        const kind = event.data?.type
        if (typeof kind === 'string' && kind.startsWith('koyorina.drive.')) finish(kind)
      }
      const timer = window.setInterval(() => { if (popup.closed) finish() }, 500)
      window.addEventListener('message', onMessage)
      popup.location.href = url
    })
  }

  /** Googleへの同意だけを済ませる（同意が切れて読めなくなったとき）。 */
  async function connect(): Promise<boolean> {
    return await guarded(async () => await throughPopup(async () => {
      const info = await request<DriveConnection>('/connection')
      return info.connected ? '' : info.connect_url
    }) === 'koyorina.drive.connected') ?? false
  }

  /** 共有リンクまたはIDを指定する。Koyorina の確認画面で許可されたら true。
   *  同意がまだのときは、確認画面が先に同意へ案内する。 */
  async function add(reference: string): Promise<boolean> {
    return await guarded(async () => {
      const kind = await throughPopup(async () =>
        (await request<{ confirm_url: string }>('/selections', 'POST', { reference })).confirm_url)
      await reload()
      return kind === 'koyorina.drive.selected'
    }) ?? false
  }

  async function reload() {
    const data = await request<{ selections: DriveSelection[] }>('/selections').catch(() => undefined)
    if (data) selections.value = data.selections
  }

  async function remove(id: string) {
    await guarded(() => request('/selections/' + encodeURIComponent(id), 'DELETE'))
    await reload()
  }

  /** フォルダ直下の一覧。ref を省くと指定したフォルダ、渡すとその配下のフォルダ。 */
  async function children(selectionId: string, ref = '', pageToken = '') {
    const query = new URLSearchParams()
    if (ref) query.set('ref', ref)
    if (pageToken) query.set('page_token', pageToken)
    const suffix = query.toString() ? `?${query}` : ''
    return guarded(() => request<{ items: DriveItem[]; next_page_token: string | null }>(
      `/selections/${encodeURIComponent(selectionId)}/children${suffix}`))
  }

  return { selections, loading, error, refresh, connect, add, remove, children }
}
