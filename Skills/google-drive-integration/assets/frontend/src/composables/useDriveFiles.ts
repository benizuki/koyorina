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
  /** 同意が切れている。画面は「接続し直す」ボタンを出し、押されたら connect() を呼ぶ。 */
  const needsConsent = ref(false)

  async function guarded<T>(work: () => Promise<T>): Promise<T | undefined> {
    loading.value = true; error.value = ''; needsConsent.value = false
    try { return await work() }
    catch (e) {
      error.value = e instanceof Error ? e.message : 'Googleドライブの処理に失敗しました。'
      needsConsent.value = e instanceof DriveRequestError && e.needsConsent
    }
    finally { loading.value = false }
  }

  async function refresh() {
    const data = await guarded(() => request<{ selections: DriveSelection[] }>('/selections'))
    if (data) selections.value = data.selections
  }

  /** Koyorina のポップアップを開き、結果の知らせを待つ。閉じられたら kind は空。
   *
   *  ポップアップは、押した操作の中ですぐ開く（通信を待ってから開くとブラウザに止められる）。
   *  知らせは、開いたURLのオリジンから、開いたウィンドウが送ったものだけを信じる。 */
  async function throughPopup(getUrl: () => Promise<string>, size = 'width=560,height=720') {
    const popup = window.open('about:blank', 'koyorina-drive', size)
    if (!popup) throw new DriveRequestError('ポップアップがブロックされています。許可してからやり直してください。')
    let url: string
    try { url = await getUrl() } catch (e) { popup.close(); throw e }
    if (!url) { popup.close(); return { kind: 'koyorina.drive.connected', ids: [] as string[] } }
    const origin = new URL(url).origin
    return new Promise<{ kind: string; ids: string[] }>(resolve => {
      const finish = (kind = '', ids: string[] = []) => {
        window.removeEventListener('message', onMessage); window.clearInterval(timer); resolve({ kind, ids })
      }
      const onMessage = (event: MessageEvent) => {
        if (event.origin !== origin || event.source !== popup) return
        const kind = event.data?.type
        if (typeof kind !== 'string' || !kind.startsWith('koyorina.drive.')) return
        const picked = Array.isArray(event.data.selections) ? event.data.selections as DriveSelection[] : []
        finish(kind, picked.map(item => item.id))
      }
      const timer = window.setInterval(() => { if (popup.closed) finish() }, 500)
      window.addEventListener('message', onMessage)
      popup.location.href = url
    })
  }

  /** ポップアップで選ばれたものを返す。やめたときは空（エラーではない）。
   *
   *  Googleの画面を通ると知らせが届かないことがある。そのときは、選ぶ前後で
   *  増えたもの・選び直されて期限が延びたものを、選ばれたものとして扱う。 */
  async function chosen(getUrl: () => Promise<string>, size?: string): Promise<DriveSelection[]> {
    const before = new Map(selections.value.map(item => [item.id, item.expires_at]))
    const { kind, ids } = await throughPopup(getUrl, size)
    await reload()
    if (kind === 'koyorina.drive.cancelled') return []
    return selections.value.filter(item => ids.length ? ids.includes(item.id) : before.get(item.id) !== item.expires_at)
  }

  /** ファイル選択ダイアログを開く（標準の方法）。同意がまだなら、先に Google の同意へ案内される。 */
  async function pick(): Promise<DriveSelection[]> {
    return await guarded(() => chosen(
      async () => (await request<{ picker_url: string }>('/picker', 'POST', {})).picker_url,
      'width=1100,height=760')) ?? []
  }

  /** 共有リンクまたはIDから指定する。要件で求められたときだけ使う。Koyorina の確認画面で許可されると成立する。 */
  async function add(reference: string): Promise<DriveSelection[]> {
    return await guarded(() => chosen(
      async () => (await request<{ confirm_url: string }>('/selections', 'POST', { reference })).confirm_url)) ?? []
  }

  /** Googleへの同意だけを済ませる（同意が切れて読めなくなったとき）。 */
  async function connect(): Promise<boolean> {
    return await guarded(async () => (await throughPopup(async () => {
      const info = await request<DriveConnection>('/connection')
      return info.connected ? '' : info.connect_url
    })).kind === 'koyorina.drive.connected') ?? false
  }

  /** 選んだファイルを、手元のファイルと同じ File として受け取る（ブラウザで処理するアプリ向け）。
   *  Google形式は format で書き出す。拡張子は付かないので、処理は mime_type と format で分ける。 */
  async function download(selection: DriveSelection, item?: DriveItem, format = ''): Promise<File | undefined> {
    const query = new URLSearchParams()
    if (item) query.set('ref', item.ref)
    if (format) query.set('format', format)
    const suffix = query.toString() ? `?${query}` : ''
    return guarded(async () => {
      const response = await fetch(api(`/selections/${encodeURIComponent(selection.id)}/content${suffix}`),
        { credentials: 'same-origin' })
      if (!response.ok) {
        const data = await response.json().catch(() => ({})) as ApiFailure
        throw new DriveRequestError(data.error || 'ファイルを読み込めませんでした。', !!data.needs_consent)
      }
      const blob = await response.blob()
      return new File([blob], (item ?? selection).name, { type: blob.type })
    })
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

  return { selections, loading, error, needsConsent, refresh, pick, add, connect, download, remove, children }
}
