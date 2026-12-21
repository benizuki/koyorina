import { onUnmounted, ref } from 'vue'
import { api } from './useApi'
import type { GenerationChoice, GenerationJob, Project } from '@/types'
import { APP_NAME } from '@/branding'

type ImportResult = { job: GenerationJob; project: Project }
type ImportEvent = ({ phase: 'completed' } & ImportResult)
  | { phase: 'analyzing' | 'saving' }
  | { phase: 'failed'; error: string; can_save_code?: boolean }

async function readImportProgress(response: Response, onEvent: (event: ImportEvent) => void) {
  if (!response.body) throw new Error('取り込みの応答を読み取れませんでした。')
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new Error('取り込み結果を確認できませんでした。')
      const lines = (pending + value).split('\n')
      pending = lines.pop() ?? ''
      for (const line of lines) {
        if (!line) continue
        const event = JSON.parse(line) as ImportEvent
        onEvent(event)
        if (event.phase === 'completed') return { job: event.job, project: event.project }
        if (event.phase === 'failed') throw new Error(event.error)
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export function useGeneration(projectId: string) {
  const jobs = ref<GenerationJob[]>([]), loading = ref(false), error = ref('')
  const importPhase = ref<'uploading' | 'analyzing' | 'saving' | 'failed'>()
  const importError = ref(''), importChatId = ref('')
  const importCanSaveCode = ref(false)
  let timer: ReturnType<typeof setTimeout> | undefined
  let disposed = false
  function mergeJob(job: GenerationJob) {
    jobs.value = [job, ...jobs.value.filter(item => item.id !== job.id)]
  }
  // 画面を開いたときに一度だけ、直近の失敗も実行環境へ確かめ直す。届かなかっただけで
  // 失敗になった記録は、実際にはまだ生成が続いていることがある。放っておくと
  // 進行中の生成を見る手立てが無くなり、二重に依頼してしまう。
  let recheckedFailure = false
  async function refresh() {
    clearTimeout(timer)
    try {
      jobs.value = await api<GenerationJob[]>(`/api/projects/${projectId}/jobs`)
      const running = jobs.value.filter(j => ['starting', 'generating'].includes(j.status))
      // 直近のものだけ。古い失敗は、いま動いている見込みがない。
      const recently = Date.now() - 2 * 60 * 60 * 1000
      const stale = recheckedFailure ? [] : jobs.value
        .filter(j => j.status === 'failed' && Date.parse(j.updated_at) > recently).slice(0, 5)
      recheckedFailure = true
      for (const job of [...running, ...stale]) {
        const current = await api<GenerationJob>(`/api/projects/${projectId}/jobs/${job.id}/refresh`, 'POST')
        jobs.value = jobs.value.map(j => j.id === current.id ? current : j)
      }
      // 一時的な準備中・通信失敗が解消したら、古い警告を画面に残さない。
      // 実行環境からの理由をそのまま出す。固定文に潰すと、準備中なのか
      // 容量・権限で作れないのかが分からず、待てば済むのか判断できない。
      const unconfirmed = jobs.value.find(j => j.unconfirmed)
      error.value = unconfirmed
        ? `${unconfirmed.unconfirmed_reason ?? '実行環境へ届きません。'}`
          + '（生成の状態を確認できていません。生成自体は続いている場合があります）'
        : ''
    } catch (e) { error.value = e instanceof Error ? e.message : '生成状態を確認できません。' }
    if (!disposed && jobs.value.some(j => ['starting', 'generating'].includes(j.status))) timer = setTimeout(refresh, 5000)
  }
  async function sendInstruction(text: string, choice: GenerationChoice) {
    loading.value = true; error.value = ''
    try {
      const job = await api<GenerationJob>(`/api/projects/${projectId}/messages`, 'POST', { text, ...choice })
      mergeJob(job)
      await refresh()
      return job.status !== 'failed'
    }
    catch (e) {
      // 別タブ・別セッションで先に開始された生成を読み込み、チャット欄に
      // そのジョブの進捗を表示できるようにする。
      await refresh()
      error.value = e instanceof Error ? e.message : '変更を依頼できません。'; return false
    }
    finally { loading.value = false }
  }
  async function approvePlan(jobId: string) {
    loading.value = true
    error.value = ''
    try {
      await api(`/api/projects/${projectId}/jobs/${jobId}/approve-plan`, 'POST', {})
      await refresh()
    } catch (e) { error.value = e instanceof Error ? e.message : '計画を承認できません。' }
    finally { loading.value = false }
  }
  async function cancel(jobId: string) {
    loading.value = true; error.value = ''
    try { await api<GenerationJob>(`/api/projects/${projectId}/jobs/${jobId}/cancel`, 'POST'); await refresh() }
    catch (e) { error.value = e instanceof Error ? e.message : '生成を止められません。' }
    finally { loading.value = false }
  }
  // 失敗・停止した生成を、作り直さずにもう一度検査する。通れば完了になる。
  // 通らなかったときは、何が足りないかを一覧で持っておき、画面に出す。
  const revalidation = ref<{ jobId: string; passed: boolean; problems: string[] }>()
  async function revalidate(jobId: string) {
    loading.value = true; error.value = ''; revalidation.value = undefined
    try {
      const result = await api<GenerationJob & { problems?: string[] }>(
        `/api/projects/${projectId}/jobs/${jobId}/revalidate`, 'POST')
      revalidation.value = { jobId, passed: result.status === 'generated', problems: result.problems ?? [] }
      await refresh()
    }
    catch (e) { error.value = e instanceof Error ? e.message : '再検査できませんでした。' }
    finally { loading.value = false }
  }
  async function generate(choice: GenerationChoice) {
    loading.value = true; error.value = ''
    try {
      const job = await api<GenerationJob>(`/api/projects/${projectId}/generate`, 'POST', choice)
      mergeJob(job)
      await refresh()
      return job.status !== 'failed'
    }
    catch (e) {
      // 409 の場合は既存の実行中ジョブが有用な結果なので、エラーだけで
      // 終了せず、ジョブ一覧を再取得して進捗表示をマウントする。
      await refresh()
      error.value = e instanceof Error ? e.message : '生成を開始できません。'
      return false
    }
    finally { loading.value = false }
  }
  async function downloadLocalPackage() {
    loading.value = true; error.value = ''
    try {
      const response = await fetch(`/api/projects/${projectId}/local-package`, {
        credentials: 'same-origin',
      })
      if (!response.ok) {
        const data = await response.json().catch(() => ({})) as { error?: string; detail?: string }
        throw new Error(data.error ?? data.detail ?? '作業パッケージを取得できませんでした。')
      }
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${APP_NAME.value.toLowerCase()}-${projectId}.zip`
      anchor.style.display = 'none'
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
      return true
    } catch (e) {
      error.value = e instanceof Error ? e.message : '作業パッケージを取得できませんでした。'
      return false
    } finally { loading.value = false }
  }
  async function uploadLocalArtifact(file: File, revision?: number, analyze = true) {
    loading.value = true; error.value = ''
    const external = revision !== undefined
    importCanSaveCode.value = false
    if (external) {
      importPhase.value = 'uploading'
      importError.value = ''
      importChatId.value = ''
    }
    try {
      const query = external ? `?revision=${revision}&analysis=${analyze ? 'ai' : 'none'}` : ''
      const response = await fetch(`/api/projects/${projectId}/local-artifact${query}`, {
        method: 'POST', credentials: 'same-origin', body: file,
        headers: { 'Content-Type': 'application/zip', Accept: external ? 'application/x-ndjson' : 'application/json' },
      })
      if (external && response.ok && response.headers.get('content-type')?.includes('application/x-ndjson')) {
        const result = await readImportProgress(response, event => {
          if (event.phase === 'analyzing' || event.phase === 'saving') importPhase.value = event.phase
          if (event.phase === 'failed') importCanSaveCode.value = !!event.can_save_code
        })
        mergeJob(result.job)
        importChatId.value = result.job.chat_id
        importPhase.value = undefined
        return result
      }
      const data = await response.json().catch(() => null) as
        ({ error?: string; detail?: string }) | null
      if (!response.ok || !data) throw new Error(data?.error ?? data?.detail ?? 'ZIPファイルを受け付けられませんでした。')
      if (external) throw new Error('ZIP取り込みの応答を読み取れませんでした。')
      await refresh()
      return { project: undefined }
    } catch (e) {
      const message = e instanceof Error ? e.message : 'ZIPファイルを受け付けられませんでした。'
      if (external) {
        importError.value = message
        importPhase.value = 'failed'
      } else {
        error.value = message
      }
    } finally { loading.value = false }
  }
  onUnmounted(() => { disposed = true; clearTimeout(timer) })
  return { jobs, loading, error, refresh, generate, sendInstruction, approvePlan, cancel, revalidate, revalidation,
    downloadLocalPackage, uploadLocalArtifact, importPhase, importError, importChatId, importCanSaveCode }
}
