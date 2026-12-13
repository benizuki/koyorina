<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { AIProvider, Project, ProjectInput, TableSpec } from '@/types'
import { useAnalysisEffort, type ModelChoices } from '@/composables/useAnalysisEffort'
import { api, ApiError } from '@/composables/useApi'
import { documentText, tableSummary } from '@/composables/specDocument'
import SpecMarkdown from './SpecMarkdown.vue'

type Change = { label: string; kind: string; before: string | TableSpec | null; after: string | TableSpec | null
  sources: string[]; destructive: boolean }
type Review = { effort?: string; id: string; status: 'pending' | 'partial' | 'applied' | 'checked'; provider: AIProvider; model?: string | null
  hash: string; changes: Change[]; notes: string[] }
const stages = {
  model: 'モデルを確認中', sources: '最新コードを取得中', prepare: '解析対象を整理中',
  ai: 'AIでコードを解析中', compare: '現在の仕様と比較中',
}
type Analysis = { effort?: string; id: string; stage: keyof typeof stages; status: 'running' | 'done' | 'failed'
  provider: AIProvider; model: string; files?: number; elapsed?: number; error?: string; review?: Review }
const analysis = ref<Analysis>()
const reconnecting = ref(false)
const elapsed = ref(0)
type Version = { revision: number; spec_revision: number; saved_at: string }
const props = defineProps<{ project: Project; busy: boolean; codeVersion: string }>()
const emit = defineEmits<{ saved: [project: Project] }>()
const path = '/api/projects/' + props.project.id + '/spec'
const open = ref(false), tab = ref('view'), draft = ref(''), editing = ref(false)
const editingDocument = computed(() => editing.value && tab.value === 'view')
const error = ref(''), progress = ref(''), notice = ref('')
const review = ref<Review | null>(null), versions = ref<Version[]>([])
const providerNames = { codex: 'Codex', gemini: 'Gemini', antigravity: 'Antigravity', claude: 'Claude', openai_compatible: 'OpenAI互換API' }
const providers = ref<AIProvider[]>([])
const preferred = ref<AIProvider>()
const provider = ref<AIProvider>()
const providerItems = computed(() => providers.value.map(value => ({
  value, title: providerNames[value] + (value === preferred.value ? '（既定）' : ''),
})))
const model = ref('')
const { effort, effortItems, restore } = useAnalysisEffort(model)
const modelItems = ref<{ title: string; value: string }[]>([])
const loadingModels = ref(false), modelWarning = ref('')
const reloadModels = ref(0)
watch([open, tab, provider, reloadModels], ([visible, section, ai], previous, onCleanup) => {
  if (previous[2] !== ai) model.value = ''
  if (!visible || section !== 'review' || !ai) return
  modelItems.value = [{ title: 'AIの既定モデル', value: '' }]
  modelWarning.value = ''
  loadingModels.value = true
  let cancelled = false, timer: number | undefined
  onCleanup(() => { cancelled = true; window.clearTimeout(timer) })
  async function load(attempt = 0) {
    try {
      const data = await api<ModelChoices>(path + '/models?provider=' + ai)
      if (cancelled) return
      if (data.preparing && attempt < 12) {
        timer = window.setTimeout(() => void load(attempt + 1), 3000)
        return
      }
      const options = data.models.map(value => ({ value, title: value + (value === data.default ? '（既定）' : '') }))
      if (!data.default) options.unshift({ title: 'AIの既定モデル', value: '' })
      modelItems.value = options
      const last = review.value?.provider === ai ? review.value : undefined
      if (!data.models.includes(model.value)) {
        model.value = last?.model && data.models.includes(last.model) ? last.model : data.default
      }
      restore(data, last?.model === model.value ? last.effort : '')
      if (!data.models.length) modelWarning.value = data.preparing ? 'モデル一覧を準備中です。' : '選択できるモデルは既定のみです。'
    } catch (e) {
      if (cancelled) return
      model.value = ''
      modelWarning.value = 'モデル一覧を取得できませんでした。' + (e as Error).message
    }
    loadingModels.value = false
  }
  void load()
})
const selected = ref<number[]>([]), previous = ref<ProjectInput>(), versionId = ref<number>()
const confirmRestore = ref(false), discard = ref(false)
const sourceState = ref<'checking' | 'changed' | 'same' | 'unknown'>('unknown')
const status = computed(() => {
  if (analysis.value) return '解析中'
  if (!review.value) return '未解析'
  if (sourceState.value === 'changed') return '解析後にコードの変更あり'
  if (sourceState.value === 'checking') return 'コードを確認中'
  if (sourceState.value === 'unknown') return '同期状態を確認できません'
  return { pending: '変更候補あり', partial: '一部反映済み', applied: '解析結果を反映済み', checked: '変更候補なし' }[review.value.status]
})
const dirty = computed(() => draft.value !== (props.project.spec_markdown || ''))
const text = computed(() => documentText(props.project, draft.value))
const blocked = computed(() => props.busy || !!progress.value || !!analysis.value)
const readable = (v: Change['after']) => typeof v === 'string' ? v || '（未設定）' : v ? tableSummary(v) : '—'
let sequence = 0
async function checkCode() {
  const token = ++sequence
  if (!review.value) return
  sourceState.value = 'checking'
  try {
    const data = await api<{hash: string}>(path + '/fingerprint')
    if (token === sequence) sourceState.value = data.hash === review.value?.hash ? 'same' : 'changed'
  } catch { if (token === sequence) sourceState.value = 'unknown' }
}
async function refresh() {
  const token = ++sequence
  try {
    const data = await api<{ analysis: Analysis | null; review: Review | null; versions: Version[]; providers: AIProvider[]; default_provider: AIProvider }>(path)
    if (token !== sequence) return
    versions.value = data.versions
    providers.value = data.providers
    preferred.value = data.default_provider
    provider.value = providers.value.find(p => p === data.review?.provider) ?? providers.value.find(p => p === preferred.value)
    if (data.analysis?.status === 'running') {
      analysis.value = data.analysis
      provider.value = data.analysis.provider
    } else if (data.analysis?.status === 'failed') {
      error.value = data.analysis.error || '前回の解析に失敗しました。'
    }
    review.value = data.review
    selected.value = []
    if (!analysis.value) await checkCode()
  } catch (e) { if (token === sequence) error.value = (e as Error).message }
}
watch(() => props.project.revision, () => {
  analysis.value = undefined
  error.value = ''
  draft.value = props.project.spec_markdown || ''
  editing.value = false
  previous.value = undefined
  versionId.value = undefined
  review.value = null
  void refresh()
}, { immediate: true })
watch(() => props.codeVersion, () => { if (review.value) void checkCode() })

function show(section: string) {
  tab.value = section
  if (review.value && !analysis.value) void checkCode()
  open.value = true
  notice.value = ''
}
function close() {
  if (dirty.value) { discard.value = true; return }
  editing.value = false
  open.value = false
}
async function run(label: string, action: () => Promise<void>) {
  progress.value = label
  error.value = notice.value = ''
  try { await action() } catch (e) { error.value = (e as Error).message }
  finally { progress.value = '' }
}
watch(() => analysis.value?.id, (id, _, onCleanup) => {
  if (!id) return
  elapsed.value = analysis.value?.elapsed ?? 0
  reconnecting.value = false
  let stopped = false, timer: number | undefined, failures = 0
  const clock = window.setInterval(() => elapsed.value++, 1000)
  onCleanup(() => {
    stopped = true
    window.clearTimeout(timer)
    window.clearInterval(clock)
  })
  async function poll() {
    let data: Analysis
    try {
      data = await api<Analysis>(path + '/analysis')
    } catch (e) {
      if (stopped) return
      if (++failures < 5 && (!(e instanceof ApiError) || e.status >= 500)) {
        reconnecting.value = true
        timer = window.setTimeout(poll, 3000)
        return
      }
      error.value = e instanceof ApiError && e.status < 500 ? e.message
        : '進捗を取得できません。解析が続いている場合があります。画面を再読み込みしてください。'
      analysis.value = undefined
      return
    }
    if (stopped) return
    failures = 0
    reconnecting.value = false
    if (data.id !== id) {
      analysis.value = undefined
      await refresh()
      return
    }
    if (data.status === 'running') {
      analysis.value = data
      elapsed.value = data.elapsed ?? elapsed.value
      timer = window.setTimeout(poll, 2000)
      return
    }
    analysis.value = undefined
    if (data.status === 'failed' || !data.review) {
      error.value = stages[data.stage].replace(/中$/, '') + 'でエラーが発生しました。' + (data.error || '')
      if (review.value) error.value += ' 表示中の候補は前回の解析結果です。'
      return
    }
    review.value = data.review
    selected.value = []
    notice.value = `解析が完了しました。変更候補は${data.review.changes.length}件です。`
    await checkCode()
  }
  void poll()
})
function analyze() {
  if (!provider.value || loadingModels.value || blocked.value) return
  const revision = props.project.revision
  return run('解析を開始しています。', async () => {
    try {
      const data = await api<Analysis>(path + '/analysis', 'POST', { revision, provider: provider.value, model: model.value, effort: effort.value })
      if (revision === props.project.revision) analysis.value = data
    } catch (e) {
      // 開始応答が届かない場合も、解析が受理済みなら二重送信せず進捗に戻る。
      if (!(e instanceof ApiError) || e.status === 409 || e.status >= 500) {
        await refresh()
        if (analysis.value) return
      }
      throw e
    }
  })
}
function save(operation: 'document' | 'apply' | 'restore') {
  const suffix = operation === 'restore' ? '/versions/' + versionId.value + '/restore' : '/' + operation
  const body = operation === 'apply' ? { review_id: review.value?.id, selected: selected.value }
    : operation === 'document' ? { markdown: draft.value } : {}
  confirmRestore.value = false
  return run('仕様を保存しています。', async () => {
    const updated = await api<Project>(path + suffix, operation === 'document' ? 'PUT' : 'POST',
      { revision: props.project.revision, ...body })
    emit('saved', updated)
    tab.value = 'view'
    notice.value = '下書きに保存しました。内容を確認してから仕様を確定してください。'
  })
}
function loadVersion(id: number) {
  previous.value = undefined
  versionId.value = id
  return run('履歴を読み込んでいます。', async () => {
    previous.value = await api<ProjectInput>(path + '/versions/' + id)
  })
}
function download() {
  const url = URL.createObjectURL(new Blob([text.value], { type: 'text/markdown;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = props.project.name + '-仕様書.md'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 60000)
}
</script>

<template>
  <v-btn variant="outlined" prepend-icon="mdi-file-document-outline" @click="show('view')">仕様書</v-btn>
  <v-btn variant="outlined" prepend-icon="mdi-source-branch-sync" @click="show('review')">
    {{ analysis ? '解析の進捗を確認' : review?.status === 'pending' ? '変更候補を確認' : 'コードから仕様を更新' }}
  </v-btn>
  <v-dialog :model-value="open" scrollable :fullscreen="editingDocument"
    :max-width="editingDocument ? undefined : 1240" :persistent="!!progress || dirty"
    aria-label="仕様書と変更履歴" @update:model-value="value => { if (!value) close() }">
    <v-card class="sheet">
      <div class="toolbar">
        <h2>{{ project.name }} の仕様書</h2>
        <span class="chip" :class="sourceState === 'changed' ? 'chip--warn' : 'chip--brand'">{{ status }}</span>
        <v-spacer />
        <v-btn icon="mdi-close" variant="text" :disabled="!!progress" aria-label="閉じる" @click="close" />
      </div>
      <v-tabs v-model="tab" density="comfortable" show-arrows :disabled="!!progress">
        <v-tab value="view">仕様書</v-tab>
        <v-tab value="review">コードから更新</v-tab>
        <v-tab value="versions">変更履歴</v-tab>
      </v-tabs>
      <v-card-text :key="tab" class="body">
        <v-alert v-if="error" type="error">{{ error }}</v-alert>
        <p v-if="notice" class="tip tip--brand">{{ notice }}</p>
        <p v-if="progress" role="status" class="tip">{{ progress }}</p>
        <div v-if="analysis" class="analysis-progress">
          <div class="actions">
            <strong role="status">{{ reconnecting ? '進捗を再取得中' : stages[analysis.stage] }}</strong>
            <span>{{ providerNames[analysis.provider] }} {{ analysis.model }}{{ analysis.effort ? ' ／ ' + analysis.effort.toUpperCase() : '' }}</span>
            <span v-if="analysis.files">対象 {{ analysis.files }} ファイル</span>
            <v-spacer />
            <span>経過 {{ Math.floor(elapsed / 60) }}分{{ elapsed % 60 }}秒</span>
          </div>
          <v-progress-linear class="my-3" indeterminate color="primary" aria-label="仕様書を解析中" />
          <div class="actions">
            <span v-for="(label, key, index) in stages" :key="key" class="chip"
              :class="{ 'chip--brand': key === analysis.stage }">
              <v-icon v-if="index < Object.keys(stages).indexOf(analysis.stage)" icon="mdi-check" size="small" />
              {{ label.replace(/中$/, '') }}
            </span>
          </div>
          <p class="mt-2">この画面を閉じても解析は続きます。</p>
        </div>
        <p v-if="busy" class="tip">生成中、閲覧中、または他の仕様項目を編集中のため、変更できません。</p>
        <p v-if="dirty && tab !== 'view'" class="tip">仕様書タブの編集内容を保存または取り消してください。</p>
        <template v-if="tab === 'view'">
          <div class="actions">
            <v-btn v-if="!editing" variant="outlined" :disabled="blocked" @click="editing = true">Markdownを編集</v-btn>
            <v-btn v-else variant="text" :disabled="!!progress" @click="draft = project.spec_markdown || ''; editing = false">編集を取り消す</v-btn>
            <v-btn variant="outlined" prepend-icon="mdi-download-outline" @click="download">Markdownを取得</v-btn>
          </div>
          <p v-if="editing" class="tip">目的・要件・テーブル構成図は登録内容から自動で追加します。本文も生成AIへ渡ります。</p>
          <details v-if="editing"><summary>Mermaidで業務フローを書く例</summary><pre>~~~mermaid
flowchart LR
  A[登録] --&gt; B[承認]
~~~</pre></details>
          <div :class="{ split: editing, editor: editing }">
            <v-textarea v-if="editing" v-model="draft" label="仕様書本文（Markdown）" rows="18"
              counter maxlength="30000" :disabled="blocked" placeholder="## 機能仕様" />
            <SpecMarkdown :text="text" />
          </div>
        </template>
        <template v-else-if="tab === 'review'">
          <p class="tip">選択したAIに最新のソースと現在の仕様を送信します。機密情報が含まれていないことを確認してください。選択した変更だけを下書きに反映し、未選択の候補は破棄します。コードや実際のDBは変更しません。</p>
          <div class="actions">
            <v-select v-if="providers.length" v-model="provider" class="analysis-provider" :items="providerItems"
              label="解析に使うAI" placeholder="AIを選択してください" density="compact" hide-details :disabled="blocked" />
            <span v-else-if="preferred" class="tip tip--warn">利用できるAIがありません。テナントのAI設定を確認してください。</span>
            <v-select v-if="provider && !analysis" v-model="model" class="analysis-model" :items="modelItems"
              label="使用するモデル" density="compact" hide-details :loading="loadingModels" :disabled="blocked || loadingModels" />
            <v-select v-if="provider && !analysis && effortItems.length" v-model="effort" :items="effortItems"
              label="思考レベル" class="analysis-provider" density="compact" hide-details :disabled="blocked || loadingModels" />
            <v-btn color="primary" :disabled="blocked || dirty || !provider || loadingModels" @click="analyze">{{ review ? 'もう一度解析' : 'コードを解析' }}</v-btn>
            <v-btn v-if="review" variant="text" :disabled="!!progress || !!analysis" @click="checkCode">同期状態を確認</v-btn>
          </div>
          <div v-if="provider && modelWarning" class="actions">
            <span class="tip tip--warn">{{ modelWarning }}</span>
            <v-btn variant="text" :disabled="blocked" @click="reloadModels++">モデル一覧を再取得</v-btn>
          </div>
          <template v-if="review && !analysis">
            <p>前回の解析　{{ providerNames[review.provider] }}{{ review.model ? ' ／ ' + review.model : '' }}{{ review.effort ? ' ／ ' + review.effort.toUpperCase() : '' }}</p>
            <p v-if="review.status === 'checked'" class="tip">今回の解析で反映できる変更候補はありませんでした。</p>
            <p v-if="sourceState === 'changed'" class="tip tip--warn">最新のコードでもう一度解析してください。</p>
            <p v-for="(note, index) in review.notes" :key="index" class="tip tip--warn">{{ note }}</p>
            <p v-if="review.status === 'pending'">{{ review.changes.length }}件の変更候補から反映するものを選んでください。テーブルは表単位で置き換わります。</p>
            <section v-for="(change, i) in review.changes" :key="review.id + i" class="change">
              <v-checkbox v-model="selected" :value="i" hide-details :disabled="blocked || dirty || sourceState !== 'same'"
                :label="(!change.after ? '削除' : change.before ? '変更' : '追加') + '　' + change.label" />
              <p v-if="change.destructive" class="tip tip--warn">既存の表または項目が仕様から削除されます。</p>
              <div class="split">
                <div v-for="side in (['before', 'after'] as const)" :key="side">
                  <strong>{{ side === 'before' ? '現在' : '変更後' }}</strong>
                  <SpecMarkdown v-if="change.kind === 'spec_markdown' && change[side]" :text="readable(change[side])" />
                  <pre v-else>{{ readable(change[side]) }}</pre>
                </div>
              </div>
              <p class="meta-text">根拠　{{ change.sources.join('、') }}</p>
            </section>
          </template>
        </template>
        <template v-else>
          <p v-if="!versions.length" class="tip">仕様を変更すると、変更前の内容がここに残ります。</p>
          <v-select v-else label="変更前の仕様" :model-value="versionId" :disabled="!!progress"
            :items="versions.map(v => ({ value: v.revision, title: '第' + v.spec_revision + '版 ／ 更新番号 ' + v.revision + ' ／ ' + new Date(v.saved_at).toLocaleString('ja-JP') }))"
            @update:model-value="loadVersion" />
          <template v-if="previous">
            <SpecMarkdown :text="documentText(previous)" />
            <details><summary>依頼文と作成条件</summary><pre>{{ previous.generation_prompt || '自動生成' }}</pre>
              <pre v-if="previous.creation_profile">{{ JSON.stringify(previous.creation_profile, null, 2) }}</pre></details>
          </template>
        </template>
      </v-card-text>
      <v-card-actions v-if="tab === 'view' && editing || tab === 'review' && review?.status === 'pending' || tab === 'versions' && previous">
        <v-spacer />
        <v-btn v-if="tab === 'view'" color="primary" variant="flat" :disabled="blocked || !dirty" @click="save('document')">本文を保存</v-btn>
        <v-btn v-if="tab === 'review'" color="primary" variant="flat" :disabled="blocked || dirty || !selected.length || sourceState !== 'same'"
          @click="save('apply')">選択した{{ selected.length }}件を反映</v-btn>
        <v-btn v-if="tab === 'versions'" variant="outlined" :disabled="blocked || dirty" @click="confirmRestore = true">この仕様を復元</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
  <v-dialog v-model="confirmRestore" max-width="480">
    <v-card title="仕様を復元しますか？">
      <v-card-text>現在の仕様を履歴に残し、名前・目的・作成条件・依頼文・本文・データ定義・要件を下書きに戻します。コードやDBは変わりません。</v-card-text>
      <v-card-actions><v-btn @click="confirmRestore = false">キャンセル</v-btn>
        <v-btn :disabled="blocked" @click="save('restore')">復元する</v-btn></v-card-actions>
    </v-card>
  </v-dialog>
  <v-dialog v-model="discard" max-width="440">
    <v-card title="未保存の本文を破棄しますか？"><v-card-actions>
      <v-btn @click="discard = false">編集に戻る</v-btn>
      <v-btn color="error" @click="discard = false; draft = project.spec_markdown || ''; editing = false; open = false">破棄して閉じる</v-btn>
    </v-card-actions></v-card>
  </v-dialog>
</template>

<style scoped>
.sheet { height: min(90dvh, 60rem); }
.toolbar, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--sp-3); }
.analysis-model { flex: 0 1 22rem; min-width: 0; }
.analysis-provider { flex: 0 1 17rem; min-width: 0; }
.toolbar { padding: var(--sp-3) var(--sp-5); }
.toolbar h2, .body { overflow-wrap: anywhere; }
.sheet > :not(.body) { flex-shrink: 0; }
.sheet .body { container: document / inline-size; padding: var(--sp-5); }
.body > * + * { margin-block-start: var(--sp-4); }
.split { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--sp-4); }
@container document (min-width: 46rem) {
  .split { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .editor { gap: var(--sp-6); align-items: start; }
  .editor > .v-textarea { position: sticky; top: var(--sp-3); }
}
.split > * { min-width: 0; }
.change { border: 1px solid var(--border-default); border-radius: var(--radius-md); padding: var(--sp-4); }
.change > * + * { margin-top: var(--sp-3); }
pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; padding: var(--sp-3);
  background: var(--surface-muted); border-radius: var(--radius-sm); margin-top: var(--sp-2); }
summary { cursor: pointer; }
</style>
