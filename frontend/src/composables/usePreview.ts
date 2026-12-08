import { computed, onUnmounted, ref } from 'vue'
import { api, ApiError } from './useApi'
import type { PreviewStatus } from '@/types'

export function usePreview(projectId: string) {
  const status = ref<PreviewStatus>(), logs = ref(''), loading = ref(false)
  // 操作（起動・再起動など）の失敗は、次の操作まで残す。状態の取り直しが成功しても、操作が通ったことには
  // ならない。一緒にすると、失敗の理由が一瞬で消え、押しても何も起きないように見える。
  const actionError = ref(''), statusError = ref('')
  const error = computed(() => actionError.value || statusError.value)
  const launching = ref(false), checkingConnection = ref(false)
  const preparing = computed(() => launching.value || status.value?.state === 'starting')
  const actionUnavailable = ref(false)
  const showError = computed(() => !!actionError.value || (!!statusError.value && !checkingConnection.value))
  let refreshId = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  let logTimer: ReturnType<typeof setTimeout> | undefined
  let disposed = false

  async function refresh() {
    clearTimeout(timer)
    const id = ++refreshId
    const before = status.value?.state
    try {
      const next = await api<PreviewStatus>(`/api/projects/${projectId}/preview`)
      if (disposed || id !== refreshId) return
      status.value = next
      checkingConnection.value = false
      // 未起動は正常なstopped状態。状態を確認できなかった警告は、直ったら消す。
      statusError.value = ''
      // 失敗に見えた起動が、実際には進んでいた。再起動の失敗（動いたまま）では消さない。
      const now = status.value.state
      if (before !== now && (now === 'starting' || now === 'running')) {
        actionError.value = ''
        actionUnavailable.value = false
      }
    }
    catch (e) {
      if (disposed || id !== refreshId) return
      checkingConnection.value = e instanceof ApiError && e.status === 503
      statusError.value = e instanceof Error ? e.message : 'プレビューの状態を確認できません。'
      if (!checkingConnection.value) return
    }
    // 起動中は細かく、それ以外もゆっくり見に行く。落ちたことに気付けるようにする。
    if (!disposed) timer = setTimeout(refresh, checkingConnection.value || preparing.value ? 4000 : 15000)
  }
  async function act(path: string, method: string, message: string, launch = false) {
    ++refreshId
    clearTimeout(timer)
    launching.value = launch
    actionUnavailable.value = false
    loading.value = true; actionError.value = ''
    try { status.value = await api<PreviewStatus>(path, method) }
    catch (e) {
      actionError.value = e instanceof Error ? e.message : message
      actionUnavailable.value = launch && e instanceof ApiError && e.status === 503
    }
    finally { loading.value = false; launching.value = false }
    await refresh()
  }
  const start = (jobId: string) => act(`/api/projects/${projectId}/jobs/${jobId}/preview`, 'POST', 'プレビューを開始できません。', true)
  const restart = () => act(`/api/projects/${projectId}/preview/restart`, 'POST', 'プレビューを再起動できません。', true)
  const stop = () => act(`/api/projects/${projectId}/preview`, 'DELETE', 'プレビューを停止できません。')
  const reset = () => act(`/api/projects/${projectId}/reset`, 'POST', 'プロジェクトをリセットできません。')
  async function loadLogs() {
    clearTimeout(logTimer)
    try { logs.value = (await api<{ logs: string }>(`/api/projects/${projectId}/preview/logs`)).logs }
    catch (e) { statusError.value = e instanceof Error ? e.message : 'ログを取得できません。' }
    // 表示している間だけ追いかける。停止は watchLogs(false) で行う。
    if (!disposed && watching) logTimer = setTimeout(loadLogs, 5000)
  }
  let watching = false
  function watchLogs(active: boolean) {
    watching = active
    clearTimeout(logTimer)
    if (active) loadLogs()
  }
  onUnmounted(() => { disposed = true; clearTimeout(timer); clearTimeout(logTimer) })
  return { status, logs, loading, error, showError, preparing, checkingConnection, actionUnavailable, refresh, start, restart, stop, reset, loadLogs, watchLogs }
}
