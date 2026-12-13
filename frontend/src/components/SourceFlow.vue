<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { providerNames, useStructure } from '@/composables/useStructure'
import { loadSourceFlow } from '@/composables/useSources'
import type { SourceCall, SourceFlowResult, SourceFlowStep } from '@/types'
import SourceFunction from './SourceFunction.vue'
import accessFunctions from '@/accessFunctions.json'
import access from '@/initialAccess.json'

const props = defineProps<{ projectId: string; generating: boolean; revision: number; readonly: boolean }>()
const result = shallowRef<SourceFlowResult>()
const loading = ref(false)
const error = ref('')
const feature = ref(-1)
const published = ref(false)
const initial = computed(() => feature.value === -1)
const guide = computed(() => [
  access.login, access.check, published.value ? access.published : access.preview,
  access.session, published.value ? access.publishedAgain : access.previewAgain,
])
const index = ref(0)
const features = computed(() => result.value?.flows.map((flow, value) => ({
  title: result.value?.structure?.analyses[value]?.title ?? flow.title, value,
  props: { subtitle: (result.value?.structure?.analyses[value] ? flow.title + ' · ' : '') + flow.steps[0].path },
  startup: flow.steps.some(s => s.startup), auth: flow.steps.some(s => s.auth),
})) ?? [])
const options = computed(() => [
  { title: '初回アクセスの認証・認可', value: -1, props: { subtitle: 'Koyorina本体' } },
  ...features.value,
])
const related = computed(() => features.value.filter(item => item.startup || item.auth))
const original = computed(() => result.value?.flows[feature.value])
const showAI = ref(true)
const saved = computed(() => result.value?.structure)
const previous = computed(() => saved.value ?? result.value?.previous)
type Flow = SourceFlowResult['flows'][number]
function endpoint(item?: Flow) {
  const receiver = item?.steps[item.link?.receive ?? 0]
  if (!receiver?.method || !receiver.route) return
  return JSON.stringify([receiver.path, receiver.start, receiver.method, receiver.route])
}
function callerMap(withAI: boolean) {
  const map = new Map<string, number[]>()
  result.value?.flows.forEach((source, i) => {
    const item = withAI ? saved.value?.analyses[i] ?? source : source
    const key = endpoint(item)
    if (!key || item.link?.receive == null) return
    const list = map.get(key) ?? []
    list.push(i)
    map.set(key, list)
  })
  return map
}
const allCallers = computed(() => callerMap(true))
const callers = computed(() => {
  const item = showAI.value ? saved.value?.analyses[feature.value] ?? original.value : original.value
  return (showAI.value ? allCallers.value : callerMap(false)).get(endpoint(item) ?? '') ?? []
})
const caller = ref<number>()
const activeFeature = computed(() => {
  if (caller.value !== undefined && callers.value.includes(caller.value)) return caller.value
  if (!original.value?.link && callers.value.length === 1) return callers.value[0]
  return feature.value
})
const analysis = computed(() => saved.value?.analyses[activeFeature.value])
const flow = computed(() => showAI.value && analysis.value ? analysis.value : result.value?.flows[activeFeature.value])
const callerItems = computed(() => callers.value.map(value => {
  const item = result.value!.flows[value]
  const first = item.steps[0]
  return { value, title: first.path + ' · ' + first.start + '行目 · ' + item.title }
}))
const focus = ref<number>()
const selectedAnalysis = computed(() => saved.value?.analyses[feature.value])
const individual = computed(() => analysis.value?.individual ?? selectedAnalysis.value?.individual)
const lastChoice = computed(() => focus.value == null ? previous.value
  : saved.value?.analyses[focus.value]?.individual ?? previous.value)
const focusTitle = computed(() => focus.value == null ? '' : features.value[focus.value]?.title)
const overview = ref(false)
const search = ref('')
const rows = computed(() => (result.value?.flows ?? []).map((source, i) => {
  const item = saved.value?.analyses[i] ?? source
  const server = item.steps.find(step => step.path.endsWith('.py'))
  const front = item.steps.find(step => !step.path.endsWith('.py'))
  const matches = allCallers.value.get(endpoint(item) ?? '') ?? []
  const paths = [...new Set(matches.map(id => result.value!.flows[id].steps[0].path))]
  const api = server?.method ? server.method + ' ' + server.route
    : item.link ? item.link.method + ' ' + item.link.url : '通信先未特定'
  return { i, title: item.title, front: front?.path ?? (paths.join('、') || '呼び出し元未特定'),
    server: server?.path, api, summary: item.summary, scope: item.individual ? "個別解析" : "" }
}).filter(row => Object.values(row).join(' ').toLowerCase().includes(search.value.trim().toLowerCase())))
const { open: confirmAI, chooseAI, provider, model, models, effort, effortItems, loading: loadingModels, retry, warning,
  error: jobError, job, running: analyzing, items: providers, poll, start } = useStructure(props, () => refresh(true))
function openAnalysis(id?: number) {
  focus.value = id
  chooseAI(lastChoice.value)
}
function functionName(i: number) {
  const step = steps.value?.[i]
  const fn = step?.definition && result.value?.definitions?.[step.definition]
  return fn ? fn.name + (fn.constant ? '' : '()') : step?.path.split('/').pop()
}
const steps = computed<SourceFlowStep[] | undefined>(() => initial.value ? guide.value : flow.value?.steps)
const link = computed(() => flow.value?.link)
const compare = ref(false)
const pair = computed(() => {
  const api = link.value
  const items = steps.value
  if (!items || api?.receive == null) return []
  return [
    { label: 'フロントエンドから送る', index: api.send, step: items[api.send] },
    { label: 'バックエンドで受け取る', index: api.receive, step: items[api.receive] },
  ]
})
const selectedCall = shallowRef<SourceCall>()
function callsFor(step: SourceFlowStep) {
  if (initial.value || !step.definition) return []
  const fn = result.value?.definitions[step.definition]
  return (fn?.sites ?? []).filter(site => site.line >= step.start && site.line <= step.end)
    .map(site => ({ site, target: result.value!.definitions[fn!.calls[site.name]] }))
}
function selectStep(i: number, call?: SourceCall) {
  selectedCall.value = call
  compare.value = false
  index.value = i
}
const current = computed(() => steps.value?.[index.value])
let version = 0
async function refresh(preserve = false) {
  const selected = preserve ? (caller.value ?? feature.value) : -1
  const id = ++version
  confirmAI.value = false
  result.value = undefined
  error.value = ''
  feature.value = -1
  index.value = 0
  loading.value = !props.generating
  if (props.generating) return
  try {
    const data = await loadSourceFlow(props.projectId)
    if (id === version) {
      result.value = data
      if (data.flows[selected]) feature.value = selected
    }
  } catch (e) {
    if (id === version) error.value = e instanceof Error ? e.message : '処理の流れを取得できませんでした。'
  } finally {
    if (id === version) loading.value = false
  }
}
watch([() => props.projectId, () => props.generating], () => refresh(), { immediate: true })
watch(feature, () => { caller.value = undefined; selectStep(0); showAI.value = true })
watch(activeFeature, () => selectStep(0))
watch(showAI, () => selectStep(0))
</script>

<template>
  <section class="flow">
    <div class="toolbar d-flex align-center ga-2">
      <v-select v-model="feature" label="調べたい機能" :items="options"
        density="compact" hide-details class="picker" />
      <v-btn v-if="result?.flows.length" size="small" variant="outlined" prepend-icon="mdi-sitemap"
        @click="overview = true">構造一覧</v-btn>
      <v-btn v-if="!readonly && result?.flows.length" variant="tonal" color="primary" size="small" prepend-icon="mdi-creation"
        :disabled="analyzing" @click="openAnalysis()">全体解析</v-btn>
      <v-btn v-if="!readonly && !initial && flow" color="primary" size="small" prepend-icon="mdi-magnify"
        :disabled="analyzing" @click="openAnalysis(caller ?? feature)">個別解析</v-btn>
      <v-btn variant="text" size="small" prepend-icon="mdi-refresh" :loading="loading"
        :disabled="generating" @click="refresh(); poll()">更新</v-btn>
    </div>
    <v-dialog v-model="overview" max-width="1050" scrollable>
      <v-card title="プロジェクトの構造">
        <v-card-text>
          <v-text-field v-model="search" prepend-inner-icon="mdi-magnify" label="機能名・ファイル名・通信先を検索"
            density="compact" hide-details class="mb-3" />
          <v-table density="comfortable">
            <thead><tr><th>機能</th><th>画面</th><th>通信方法と送り先</th><th>サーバー</th></tr></thead>
            <tbody><tr v-for="row in rows" :key="row.i">
              <td><v-btn variant="text" color="primary" size="small" @click="feature = row.i; overview = false">{{ row.title }}</v-btn>
                <small v-if="row.scope" class="layer">{{ row.scope }}</small>
                <p v-if="row.summary">{{ row.summary }}</p></td>
              <td>{{ row.front ?? '—' }}</td><td>{{ row.api }}</td><td>{{ row.server ?? '—' }}</td>
            </tr></tbody>
          </v-table>
          <p v-if="!rows.length" class="tip">一致する機能はありません。</p>
        </v-card-text>
        <v-card-actions><v-btn @click="overview = false">閉じる</v-btn></v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog v-model="confirmAI" max-width="530" scrollable>
      <v-card :title="focus != null ? 'この機能を詳しく解析' : previous ? 'プロジェクト全体の構造を再解析' : 'プロジェクト全体の構造を解析'">
        <v-card-text class="analysis-fields">
          <div v-if="focus != null">
            <strong>{{ focusTitle }}</strong>
            <p>選んだ機能に関連する画面、通信先の候補、Pythonの呼び出し先のコードを一部抜粋して選択したAIに送ります。見つかったつながりは構造一覧にも反映します。</p>
          </div>
          <p v-else>検出した {{ result?.flows.length }} 件の処理を対象に、画面の関数とAPIのコードの一部を選択したAIへ分けて送信します。複数回のAI利用が発生する場合があります。</p>
          <div v-if="lastChoice">
            <p>前回の解析　{{ providerNames[lastChoice.provider] }} · {{ lastChoice.model || 'AIの既定モデル' }}{{ lastChoice.effort ? ' · ' + lastChoice.effort.toUpperCase() : '' }}</p>
            <p v-if="providers.length && !providers.some(p => p.value === lastChoice?.provider)">前回のAIは現在利用できません。</p>
            <p>今回使うAIとモデルを選んでください。解析に成功すると結果を更新します。</p>
          </div>
          <p v-if="focus == null && saved">コードが同じ場合、個別解析で確認したつながりを保持します。</p>
          <v-select v-model="provider" :items="providers" label="使用するAI" density="compact" />
          <v-select v-model="model" :items="models" label="使用するモデル" density="compact"
            :loading="loadingModels" :disabled="!provider || loadingModels" />
          <v-select v-if="effortItems.length" v-model="effort" :items="effortItems" label="思考レベル"
            hint="高くすると解析に時間がかかる場合があります。" persistent-hint density="compact"
            :disabled="loadingModels || analyzing" />
          <p v-if="!providers.length">利用できるAIがありません。テナントのAI設定を確認してください。</p>
          <p v-if="warning">{{ warning }} <v-btn variant="text" @click="retry++">一覧を再取得</v-btn></p>
          <p>機密情報の候補を一部除きます。送信できない情報が含まれる場合はキャンセルしてください。解析結果はプロジェクトに保存し、ファイルを閲覧できる人と共有します。</p>
          <v-alert v-if="jobError" type="warning" density="compact">{{ jobError }}</v-alert>
        </v-card-text>
        <v-card-actions>
          <v-btn @click="confirmAI = false">キャンセル</v-btn>
          <v-btn color="primary" variant="flat" :disabled="!provider || loadingModels || analyzing || !result"
            @click="result && start(result.hash, focus)">{{ focus != null ? '送信して個別解析' : previous ? '送信して再解析' : '送信して解析' }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
    <div v-if="saved" class="meta-text">
      保存済み　{{ Object.keys(saved.analyses).length }} / {{ result?.flows.length }} 件をAIで整理 · 最終更新（{{ saved.feature != null ? '個別解析' : '全体解析' }}）
      {{ providerNames[saved.provider] }} {{ saved.model }}{{ saved.effort ? ' · ' + saved.effort.toUpperCase() : '' }} · {{ new Date(saved.saved * 1000).toLocaleString('ja-JP') }}
    </div>
    <p v-if="result?.stale" class="tip">保存時からコードまたは解析方法が変わりました。最新コードの図を表示中です。対象の機能を選んで個別解析するか、全体を再解析してください。</p>
    <p v-if="analyzing" class="tip">{{ job?.feature != null ? '個別解析中 · ' + (features[job.feature]?.title ?? '') : 'プロジェクト全体を解析中' }} {{ job?.total ? job.completed + ' / ' + job.total + ' 組完了' : '・準備中' }}。この画面を閉じても続きます。</p>
    <v-alert v-if="jobError || job?.status === 'failed'" type="warning" density="compact">
      {{ jobError || job?.error }} <v-btn v-if="jobError" variant="text" @click="poll">状態を確認</v-btn>
    </v-alert>
    <v-select v-if="callers.length > 1" label="このAPIを呼び出す画面・処理"
      :items="callerItems" :model-value="callers.includes(activeFeature) ? activeFeature : undefined"
      density="compact" hide-details class="flex-grow-0 mt-2" @update:model-value="caller = $event" />
    <div v-if="!initial && flow" class="connection meta-text">
      <span>画面{{ flow.steps[0].path.endsWith('.py') ? (callers.length ? ' · 候補あり' : ' · 未特定') : ' · 検出' }}</span>
      <span>→ API{{ flow.steps[0].method || link?.receive != null ? ' · 対応あり' : ' · 未特定' }}</span>
      <span v-if="link?.receive != null">→ 応答後の処理{{ link.resume != null ? ' · 対応あり' : ' · 未特定' }}</span>
    </div>
    <div v-if="analysis || saved?.analyses[feature] || (!showAI && saved && !initial)" class="ai-result">
      <div class="d-flex align-center justify-space-between">
        <strong>{{ showAI ? 'AIの推定' : '元の図' }}</strong>
        <v-btn size="small" variant="text" @click="showAI = !showAI">{{ showAI ? '元の図を見る' : '解析結果を見る' }}</v-btn>
      </div>
      <template v-if="showAI">
        <p v-if="individual" class="layer">個別解析 · {{ providerNames[individual.provider] }} {{ individual.model }}{{ individual.effort ? ' · ' + individual.effort.toUpperCase() : '' }} · {{ new Date(individual.saved * 1000).toLocaleString('ja-JP') }}</p>
        <p>{{ flow?.summary }}</p>
        <details v-if="activeFeature !== feature && selectedAnalysis">
          <summary>APIの解析結果</summary>
          {{ selectedAnalysis.summary }} {{ selectedAnalysis.reason }} {{ selectedAnalysis.response }}
        </details>
        <details open><summary>つながりの根拠と処理結果</summary>{{ flow?.reason }} {{ flow?.response }}</details>
      </template>
    </div>
    <p v-if="generating" class="tip">作成が終わると、最新のコードから図を作ります。</p>
    <v-alert v-else-if="error" type="warning" density="compact">{{ error }}</v-alert>
    <p v-else-if="loading" class="tip">コードから処理の流れを調べています。</p>
    <p v-if="result?.partial" class="tip">サイズや件数の上限、構文エラーなどで一部を省略しました。</p>
    <p v-if="result && !current" class="tip">図にできる処理が見つかりませんでした。Vueのボタン操作や通信、FastAPIの処理に対応しています。「いまのファイル」でコードを確認できます。</p>
    <template v-if="current">
      <div v-if="initial" class="bridge">
        <v-btn-toggle v-model="published" mandatory color="primary" density="compact" variant="outlined" divided>
          <v-btn :value="false" size="small">プレビュー</v-btn>
          <v-btn :value="true" size="small">公開版</v-btn>
        </v-btn-toggle>
        <small>専用ホストで初めて開くときの流れです。ローカル環境では本体のログイン状態を直接使います。</small>
      </div>
      <div v-else-if="pair.length && link" class="bridge">
        <div>
          <small>{{ showAI && analysis ? 'AIの推定' : 'コードから推定' }} · フロントエンド → バックエンド{{ link.resume != null ? ' → フロントエンド' : '' }}</small>
          <div class="connection">
            <button @click="selectStep(link.send)">{{ functionName(link.send) }}</button>
            <strong>→ {{ link.method }} {{ link.url }} →</strong>
            <button @click="selectStep(link.receive!)">{{ functionName(link.receive!) }}</button>
            <button v-if="link.resume != null" @click="selectStep(link.resume)">→ 応答後の処理</button>
          </div>
        </div>
        <small v-if="link.resume == null">応答後に画面で結果を使う箇所は特定できませんでした。</small>
        <v-btn size="small" color="primary" variant="tonal" prepend-icon="mdi-compare-horizontal"
          :aria-pressed="compare" @click="compare = !compare">{{ compare ? '個別の処理に戻る' : '送信と受信を見比べる' }}</v-btn>
      </div>
      <p v-else-if="flow?.steps[0].method" class="tip">
        {{ flow.steps[0].method }} {{ flow.steps[0].route }} ·
        {{ callers.length ? '呼び出し元が複数あります。上の一覧で画面を選ぶと一連の流れを表示します。' : '呼び出し元の画面を特定できなかったため、バックエンドのみ表示しています。' }}
      </p>
      <p v-else-if="link" class="tip">{{ link.method }} {{ link.url }} の受け取り先が{{ link.ambiguous ? '複数あるため、対応先を特定できません。' : '見つかりません。画面側のコードを表示します。' }}</p>
      <p v-else-if="!readonly && !flow?.summary && !current.path.endsWith('.py')" class="tip">画面側の処理まで確認できました。「個別解析」で通信先を探せます。</p>
      <p v-else-if="!flow?.summary" class="tip">図の処理を選ぶと、該当するコードが開きます。コードから推定した流れです。</p>
      <div class="layout">
        <nav aria-label="処理の流れ">
          <template v-for="(step, i) in steps" :key="i">
            <v-icon v-if="i" icon="mdi-arrow-down" size="small" class="align-self-center" />
            <button type="button" :aria-pressed="compare ? pair.some(item => item.index === i) : index === i && !selectedCall"
              @click="selectStep(i)">
              <small v-if="initial && !i" class="layer">Koyorina本体</small>
              <small v-else-if="!initial && (i === 0 || i === link?.receive || i === link?.resume)" class="layer">{{ step.path.endsWith('.py') ? 'バックエンド' : 'フロントエンド' }}</small>
              <strong>{{ i + 1 }}. {{ step.title }}</strong>
              <small v-if="!initial && step.definition && !step.title.includes(functionName(i) ?? '')">{{ functionName(i) }}</small>
              <small>{{ step.path.split('/').pop() }} · {{ step.start }}行目</small>
            </button>
            <button v-for="({ site, target }, n) in callsFor(step)" :key="n" type="button" class="call"
              :aria-pressed="!compare && index === i && selectedCall === site" @click="selectStep(i, site)">
              <strong>↳ {{ site.name }}()</strong>
              <small>{{ site.line }}行目から呼び出し → {{ target.path.split('/').pop() }} · {{ target.start }}行目</small>
            </button>
          </template>
        </nav>
        <div v-if="compare && pair.length" class="detail">
          <p>送信先のURLと通信方法が、受け取り側の指定とどう対応するか確認してみましょう。</p>
          <template v-for="item in pair" :key="item.index">
            <div>
              <strong>{{ item.label }}</strong>
              <small>{{ item.step.path }} · {{ item.step.start }}行目</small>
              <p>{{ item.step.detail }}</p>
            </div>
            <SourceFunction :step="item.step" :definitions="result?.definitions" :sources="result?.sources" compact />
          </template>
        </div>
        <div v-else class="detail">
          <div v-if="selectedCall" aria-live="polite">
            <strong>{{ functionName(index) }} → {{ selectedCall.name }}()</strong>
            <p>{{ current.path }} の{{ selectedCall.line }}行目から呼び出しています。</p>
          </div>
          <div v-else aria-live="polite">
            <strong>{{ index + 1 }}. {{ current.title }}</strong>
            <p>{{ current.detail }}</p>
          </div>
          <SourceFunction :key="activeFeature + '-' + index + '-' + published" :step="current"
            :entry="selectedCall" @returned="selectedCall = undefined"
            :definitions="initial ? accessFunctions : result?.definitions" :sources="initial ? undefined : result?.sources" />
          <template v-if="initial && result && index === guide.length - 1">
            <strong>生成アプリの処理へ</strong>
            <small v-if="!related.length">画面表示時の処理や利用者確認をコードから特定できませんでした。</small>
            <div v-else class="related">
              <button v-for="item in related" :key="item.value" type="button" @click="feature = item.value">
                <small>{{ [item.startup && '画面表示時', item.auth && '利用者確認'].filter(Boolean).join(' · ') }}</small>
                {{ item.title }} →
              </button>
            </div>
          </template>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.toolbar { flex-wrap: wrap; }
.analysis-fields { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: var(--sp-5); }
.flow, .detail, nav { display: flex; flex-direction: column; min-height: 0; }
.flow { container: flow / inline-size; flex: 1; gap: var(--sp-3); font-size: var(--fs-sm); min-height: 26rem; }
.ai-result { overflow: auto; max-height: 9rem; flex-shrink: 0; }
.ai-result summary { cursor: pointer; color: var(--text-brand); }
.connection { display: flex; gap: var(--sp-2); align-items: center; flex-wrap: wrap; }
.connection button { color: var(--text-brand); padding: var(--sp-1); }
.bridge { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: var(--sp-2); background: var(--surface-subtle); padding: var(--sp-3);
  border-radius: var(--radius-md); overflow-wrap: anywhere; }
.layer { font-weight: var(--fw-medium); color: var(--text-brand); }
.related { display: grid; gap: var(--sp-1); max-height: 9rem; overflow: auto; flex-shrink: 0; }
.picker { min-width: min(15rem, 100%); }
.layout { display: grid; grid-template-columns: minmax(11rem, 30%) minmax(0, 1fr);
  flex: 1; min-height: 18rem; gap: var(--sp-3); }
nav { overflow: auto; }
nav .call { margin: var(--sp-1) 0 0 var(--sp-4); padding-block: var(--sp-1); }
.call strong { color: var(--text-brand); }
button { border: 1px solid var(--border-default); border-radius: var(--radius-md);
  padding: var(--sp-2); text-align: left; }
button:hover { background: var(--surface-subtle); }
button[aria-pressed=true] { background: var(--surface-accent); color: var(--text-brand); border-color: currentColor; }
small { display: block; font-size: var(--fs-xs); color: var(--ink-3); }
.detail { gap: var(--sp-2); overflow: auto; }
.detail :deep(.code) { min-height: 8rem; }
.detail, button { overflow-wrap: anywhere; }
@container flow (max-width: 45rem) {
  .toolbar { flex-wrap: wrap; }
  .picker { flex-basis: 100%; }
  .layout { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto minmax(0, 1fr); }
  nav { flex-direction: row; }
  nav button { flex: 0 0 10rem; }
  nav .v-icon { transform: rotate(-90deg); }
}
</style>
