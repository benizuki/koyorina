<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/composables/useApi'
import { useModels, modelRole } from '@/composables/useModels'
import RoleEffort from './RoleEffort.vue'
import type { AIProvider, GenerationRoles, ModelRole } from '@/types'

const path = '/api/system/generation-roles'
const { models, refresh, codexStatus, codexCached, loading, retrying, failed } = useModels()
const loaded = ref(false), enabled = ref(false), saving = ref(false)
const error = ref(''), saved = ref(false)
const coder = ref<ModelRole>(), reviewer = ref<ModelRole>(), planner = ref<ModelRole | null>(null)
const tester = ref<ModelRole | null>(null)
const security = ref<ModelRole | null>(null), fast = ref<ModelRole | null>(null), quality = ref<ModelRole | null>(null)
const approval = ref(false), repair = ref(false), priced = ref(false), budget = ref(0)
// cached は再利用された入力の単価。空なら通常の入力単価で計算する。
type Rate = { input: number; output: number; cached?: number | '' | null }
type Quote = { yen: number; date: string; prices: Record<string, Rate & { source: string }> }
const rates = ref<Record<string, Partial<Rate>>>({})
const quote = ref<Quote>()
const fetching = ref(false)
const priceError = ref('')
async function fetchPrices() {
  fetching.value = true
  priceError.value = ''
  quote.value = undefined
  const selected = keys.value
  try {
    const result = await api<Quote>(path + '/prices', 'POST', selected.map(key => {
      const split = key.indexOf(':')
      return { provider: key.slice(0, split), model: key.slice(split + 1) }
    }))
    if (selected === keys.value) quote.value = result
  } catch (e) { priceError.value = (e as Error).message }
  finally { fetching.value = false }
}
function applyPrice(key: string) {
  const price = quote.value?.prices[key]
  if (price) rates.value[key] = { input: price.input, output: price.output, cached: price.cached }
}
// 選択肢にCodexが無い、または古い理由。自動で取り直す間は、待てばよいことを伝える。
const modelNotice = computed(() => {
  if (failed.value) return 'モデルの一覧を取得できませんでした。'
  const status = codexStatus.value
  if (status === 'disabled') return 'この管理者はCodexの利用がオフのため、Codexのモデルは表示されません。利用者の設定でオンにできます。'
  if (status === 'disconnected') return 'Codexのモデルを選ぶには、Codexに接続してから再取得してください。'
  if (status !== 'preparing' && status !== 'unavailable') return ''
  if (codexCached.value) {
    return '前回取得したCodexのモデルを表示しています。' + (retrying.value ? '最新の一覧を確認中です。' : '最新の一覧は取得できませんでした。')
  }
  if (retrying.value) return status === 'preparing' ? 'Codexのモデルを取得しています…' : 'Codexのモデルを取得できませんでした。自動で取り直しています…'
  return status === 'preparing' ? 'Codexの起動に時間がかかっています。少し待ってから再取得してください。' : 'Codexのモデルを取得できませんでした。'
})
const refetchable = computed(() => failed.value || (!retrying.value && !!codexStatus.value
  && ['preparing', 'unavailable', 'disconnected'].includes(codexStatus.value)))
const automatic = ref(false)
const selector = ref<ModelRole>()
const pool = ref<ModelRole[]>([])
const providers = ref<AIProvider[]>([])
const providerChoices = [
  { title: 'Codex', value: 'codex' }, { title: 'Gemini', value: 'gemini' },
  { title: 'Anthropic（Claude）', value: 'claude' }, { title: 'OpenAI互換API', value: 'openai_compatible' },
]
const available = computed(() => models.value.map(m => ({ title: m.label, value: modelRole(m) })))
// 保存済みのモデルが一覧に無い間は、選択肢ではなく担当の指定がそのまま渡る。その場合もモデル名を出す。
type ModelItem = { title: string; value: ModelRole } | ModelRole
const modelItem = {
  itemTitle: (item: ModelItem) => 'title' in item ? item.title : `${item.model}（一覧にありません）`,
  itemValue: (item: ModelItem) => 'title' in item ? item.value : item,
}
const allowed = computed(() => available.value.filter(m => providers.value.includes(m.value.provider)))
const coders = computed(() => automatic.value ? [coder.value] : [coder.value, fast.value, quality.value])
const keys = computed(() => [...new Set([...(automatic.value ? pool.value : []), ...coders.value, planner.value, reviewer.value, tester.value, security.value]
  .filter((m): m is ModelRole => !!m).map(m => m.provider + ':' + m.model))])
watch(keys, list => {
  quote.value = undefined
  priceError.value = ''
  for (const key of list) rates.value[key] ??= {}
}, { flush: 'sync' })
watch(planner, value => { if (!value) approval.value = false })
watch([security, fast, quality, approval, repair, priced, budget, rates], () => { saved.value = false }, { deep: true })
const priceValid = (value?: number) => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1e9
const hasCached = (rate: Partial<Rate>) => rate.cached !== undefined && rate.cached !== null && rate.cached !== ''
const quoteText = (rate?: Partial<Rate>) => rate && hasCached(rate) ? ` ／ キャッシュ入力 ${rate.cached} 円` : ''
const choices = computed(() => automatic.value
  ? allowed.value.filter(m => pool.value.some(c => matches(m.value, c))) : available.value)
const textModels = computed(() => choices.value.filter(({ value }) =>
  ['codex', 'gemini', 'claude', 'openai_compatible'].includes(value.provider) && !coders.value.some(m => m?.model === value.model)))
// 担当ごとの思考の深さ。空文字は指定なし（AIおまかせなら自動、それ以外はモデル既定）。
type EffortRole = 'coder' | 'fast_coder' | 'quality_coder' | 'planner' | 'tester' | 'reviewer' | 'security'
const efforts = ref<Record<EffortRole, string>>({
  coder: '', fast_coder: '', quality_coder: '', planner: '', tester: '', reviewer: '', security: '' })
const assigned = computed<Record<EffortRole, ModelRole | null | undefined>>(() => ({
  coder: coder.value, fast_coder: automatic.value ? null : fast.value, quality_coder: automatic.value ? null : quality.value,
  planner: planner.value, tester: tester.value, reviewer: reviewer.value, security: security.value }))
const levels = computed(() => {
  const order = ['minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra']
  const result = {} as Record<EffortRole, string[]>
  for (const role of Object.keys(efforts.value) as EffortRole[]) {
    const target = assigned.value[role]
    // 自動で選ぶ担当はモデルが依頼ごとに変わるので、候補のどれかで使える深さを出す。
    const list = !target ? [] : automatic.value && role !== 'security' ? pool.value : [target]
    const supported = new Set(models.value.filter(m => list.some(c => matches(modelRole(m), c))).flatMap(m => m.efforts))
    result[role] = order.filter(level => supported.has(level))
  }
  return result
})
const listed = (role: ModelRole) => models.value.some(m => matches(modelRole(m), role))
// 一覧を読み終える前と、担当のモデルが一覧に無い間（取得の失敗など）は、保存済みの指定を消さない。
watch([levels, loaded], () => {
  if (!loaded.value || !models.value.length || codexStatus.value === 'preparing') return
  for (const role of Object.keys(efforts.value) as EffortRole[]) {
    const target = assigned.value[role]
    if (target && !(automatic.value && role !== 'security' ? pool.value : [target]).every(listed)) continue
    if (efforts.value[role] && !levels.value[role].includes(efforts.value[role])) efforts.value[role] = ''
  }
})
watch(efforts, () => { saved.value = false }, { deep: true })
const matches = (a: ModelRole, b?: ModelRole | null) => a.provider === b?.provider && a.model === b.model
function seedCandidates(value: boolean | null) {
  if (!value || pool.value.length) return
  const existing = [coder.value, reviewer.value, planner.value, tester.value, security.value, fast.value, quality.value]
  pool.value = existing.filter((m): m is ModelRole => !!m)
    .filter((m, i, list) => list.findIndex(c => matches(m, c)) === i)
  providers.value = [...new Set(pool.value.map(m => m.provider))]
  selector.value = planner.value ?? reviewer.value
}
watch(providers, list => {
  pool.value = pool.value.filter(c => list.includes(c.provider))
})
watch([pool, automatic], () => {
  saved.value = false
  if (!automatic.value) return
  const list = pool.value
  if (new Set(list.map(m => m.model)).size < 2) return
  if (!list.some(m => matches(m, selector.value))) selector.value = list[0]
  if (!list.some(m => matches(m, coder.value))) coder.value = list[0]
  const others = list.filter(m => m.model !== coder.value?.model)
  if (!others.some(m => matches(m, reviewer.value))) reviewer.value = others[0]
  for (const role of [planner, tester, security]) {
    if (role.value && !others.some(m => matches(m, role.value))) role.value = others[0] ?? null
  }
})
watch(selector, () => { saved.value = false })
const poolValid = computed(() => !automatic.value || (pool.value.length >= 2 && pool.value.length <= 16
  && providers.value.every(p => pool.value.some(m => m.provider === p))
  && choices.value.length === pool.value.length && choices.value.some(m => matches(m.value, selector.value))))
const valid = computed(() => !enabled.value || (poolValid.value && choices.value.some(m => matches(m.value, coder.value))
  && coders.value.every(c => !c || choices.value.some(m => matches(m.value, c)))
  && (!security.value || textModels.value.some(m => matches(m.value, security.value)))
  && (!priced.value || (priceValid(budget.value) && keys.value.every(key => {
    const r = rates.value[key]
    return r && priceValid(r.input) && priceValid(r.output) && (!hasCached(r) || priceValid(r.cached as number))
  })))
  && textModels.value.some(m => matches(m.value, reviewer.value))
  && (!tester.value || textModels.value.some(m => matches(m.value, tester.value)))
  && (!planner.value || textModels.value.some(m => matches(m.value, planner.value)))))

function changeCoder(value: ModelRole) {
  saved.value = false
  if (automatic.value) {
    const other = pool.value.find(m => m.model !== value.model)
    if (reviewer.value?.model === value.model) reviewer.value = other
    for (const role of [planner, tester, security]) {
      if (role.value?.model === value.model) role.value = other ?? null
    }
    return
  }
  if (reviewer.value?.model === value.model) reviewer.value = undefined
  if (tester.value?.model === value.model) tester.value = null
  if (planner.value?.model === value.model) planner.value = null
}

onMounted(async () => {
  void refresh()
  try {
    const { roles } = await api<{ roles: GenerationRoles | null }>(path)
    enabled.value = !!roles
    automatic.value = !!roles?.automatic
    selector.value = roles?.automatic?.selector
    pool.value = roles?.automatic?.candidates ?? []
    providers.value = [...new Set(pool.value.map(m => m.provider))]
    security.value = roles?.security ?? null
    fast.value = roles?.fast_coder ?? null
    quality.value = roles?.quality_coder ?? null
    approval.value = !!roles?.approve_plan
    repair.value = !!roles?.auto_repair
    priced.value = !!roles?.pricing
    budget.value = roles?.pricing?.budget ?? 0
    rates.value = roles?.pricing?.rates ?? {}
    tester.value = roles?.tester ?? null
    planner.value = roles?.planner ?? null
    coder.value = roles?.coder
    reviewer.value = roles?.reviewer
    Object.assign(efforts.value, roles?.efforts)
    loaded.value = true
  } catch (e) { error.value = (e as Error).message }
})
async function save() {
  saving.value = true
  error.value = ''
  saved.value = false
  try {
    const roles = { coder: coder.value, reviewer: reviewer.value, approve_plan: approval.value, auto_repair: repair.value,
      ...(automatic.value && { automatic: { selector: selector.value, candidates: pool.value } }),
      ...(security.value && { security: security.value }), ...(!automatic.value && fast.value && { fast_coder: fast.value }),
      ...(!automatic.value && quality.value && { quality_coder: quality.value }),
      ...(priced.value && { pricing: { rates: Object.fromEntries(keys.value.map(k => {
        const rate = rates.value[k]!
        return [k, { input: rate.input, output: rate.output, ...(hasCached(rate) && { cached: rate.cached }) }]
      })), budget: budget.value } }),
      efforts: Object.fromEntries(Object.entries(efforts.value).filter(([role, level]) => level && assigned.value[role as EffortRole])),
      ...(planner.value && { planner: planner.value }), ...(tester.value && { tester: tester.value }) }
    await api(path, 'PUT', { roles: enabled.value ? roles : null })
    saved.value = true
  } catch (e) { error.value = (e as Error).message }
  finally { saving.value = false }
}
</script>

<template>
  <section>
    <p>アプリ生成に使うAIと担当を設定します。実装とレビューに加えて、計画・テスト・セキュリティ審査の担当を任意で指定できます。</p>
    <v-switch v-model="enabled" label="マルチモデルを有効にする" color="primary" hide-details
      :disabled="!loaded || saving" @update:model-value="saved = false" />
    <template v-if="enabled">
      <v-switch v-model="automatic" label="AIおまかせを標準にする" @update:model-value="seedCandidates" color="primary" hide-details :disabled="saving" />
      <div v-if="automatic" class="my-4">
        <p>開発チャットではモデル選択を省き、依頼ごとに担当を決めます。許可するAIの種類とモデルを選んでください。</p>
        <v-select v-model="providers" :items="providerChoices" multiple chips closable-chips
          label="自動で使用を許可するAI" class="my-4" :disabled="saving" />
        <v-select v-model="pool" :items="allowed" v-bind="modelItem" multiple chips closable-chips
          label="候補モデル（2〜16件）" class="mb-4" :disabled="saving"
          no-data-text="利用可能なAIを選択し、接続設定を確認してください" />
        <v-select v-model="selector" :items="choices" v-bind="modelItem" label="担当を選定するモデル" :disabled="saving" class="mb-4" />
        <p class="meta">選定担当には仕様・変更依頼・画像枚数と設定済みの単価を渡します。下の各欄で使う工程と、選定失敗時の既定モデルを指定します。セキュリティ審査だけは選定せず、指定したモデルをそのまま使います。未指定の工程は実行しません。</p>
        <p class="meta">思考の深さを指定した工程は、選んだモデルが対応していればその深さを使います。「自動」では依頼に合わせて決めます。</p>
        <p v-if="!poolValid" class="text-warning">許可したAIごとに候補を1件以上、全体で2〜16件選び、選定担当を指定してください。</p>
      </div>
      <div class="role mb-4">
        <v-select v-model="coder" :items="choices" v-bind="modelItem" :label="automatic ? '既定の実装・自動修復' : '実装・自動修復'" :disabled="saving"
          @update:model-value="changeCoder" />
        <RoleEffort v-model="efforts.coder" role="実装" :levels="levels.coder" :automatic="automatic" :disabled="saving" />
      </div>
      <details v-if="!automatic" class="mt-3 mb-4">
        <summary>自動選択・モード別の実装モデル（任意）</summary>
        <p class="meta mb-2">開発チャットで「マルチモデルで生成」をオンにし、「生成モード」で「自動」を選びます。要件数・テーブル数・変更内容に応じて高速・標準・高品質を切り替えます。未指定のモードでは上の実装モデルを使います。</p>
        <div class="role mb-4">
          <v-select v-model="fast" :items="choices" v-bind="modelItem" clearable label="高速" :disabled="saving" />
          <RoleEffort v-if="fast" v-model="efforts.fast_coder" role="高速" :levels="levels.fast_coder" :automatic="false" :disabled="saving" />
        </div>
        <div class="role mb-4">
          <v-select v-model="quality" :items="choices" v-bind="modelItem" clearable label="高品質" :disabled="saving" />
          <RoleEffort v-if="quality" v-model="efforts.quality_coder" role="高品質" :levels="levels.quality_coder" :automatic="false" :disabled="saving" />
        </div>
      </details>
      <div class="role mb-3">
        <v-select v-model="planner" :items="textModels" v-bind="modelItem" label="計画・設計（任意）" clearable :disabled="saving"
          placeholder="計画を省略" persistent-placeholder no-data-text="実装と異なる計画モデルがありません"
          hint="仕様と変更依頼から計画を作り、実装とレビューに渡します。レビューと同じモデルも選べます。"
          persistent-hint @update:model-value="saved = false" />
        <RoleEffort v-if="planner" v-model="efforts.planner" role="計画・設計" :levels="levels.planner" :automatic="automatic" :disabled="saving" />
      </div>
      <v-checkbox v-model="approval" label="依頼者の計画承認を必須にする（15分で期限切れ）"
        :disabled="!planner || saving" density="compact" class="mb-3" hide-details />
      <div class="role mb-3">
        <v-select v-model="tester" :items="textModels" v-bind="modelItem" label="独立テスト（任意）" clearable :disabled="saving"
          placeholder="通常の自動検査のみ" persistent-placeholder no-data-text="実装と異なるテストモデルがありません"
          hint="実装と並行してAPIや画面のテストを作成します。計画やレビューと同じモデルも選べます。"
          persistent-hint @update:model-value="saved = false" />
        <RoleEffort v-if="tester" v-model="efforts.tester" role="独立テスト" :levels="levels.tester" :automatic="automatic" :disabled="saving" />
      </div>
      <div class="role mb-4">
        <v-select v-model="reviewer" :items="textModels" v-bind="modelItem" label="独立レビュー" :disabled="saving"
          no-data-text="実装と異なるレビューモデルがありません" @update:model-value="saved = false" />
        <RoleEffort v-model="efforts.reviewer" role="独立レビュー" :levels="levels.reviewer" :automatic="automatic" :disabled="saving" />
      </div>
      <div class="role mb-3">
        <v-select v-model="security" :items="textModels" v-bind="modelItem" label="セキュリティ審査（任意）" clearable :disabled="saving"
          :hint="(automatic ? 'AIおまかせでも、ここで選んだモデルに固定します。' : '') + '仕様とソースを分けて送り、権限の漏れや入力の扱いなどの弱点を調べます。ローカル検査は常に実施します。'"
          persistent-hint />
        <RoleEffort v-if="security" v-model="efforts.security" role="セキュリティ審査" :levels="levels.security" :automatic="automatic" :disabled="saving" />
      </div>
      <v-checkbox v-model="repair" label="レビュー・セキュリティ審査の指摘を1回自動修復して再検査する（高速を除く）"
        :disabled="saving" density="compact" hide-details />
      <v-checkbox v-model="priced" label="モデル別の概算料金を表示する" density="compact" hide-details :disabled="saving" />
      <div v-if="priced" class="my-3">
        <p>100万トークンあたりの契約単価（円）を入力します。0円は無料として計算します。同じ内容を続けて送ると入力の多くが割引になるため、キャッシュ入力の単価も設定してください。空欄なら通常の入力単価で計算し、実際より高めに出ます。</p>
        <v-btn variant="outlined" class="my-2" :disabled="saving || !keys.length" :loading="fetching"
          prepend-icon="mdi-cloud-download-outline" @click="fetchPrices">公開単価を取得</v-btn>
        <p class="meta">Models.dev の基本単価を Frankfurter の為替で円換算します。長文・キャッシュの書き込み・月額契約などで実際の料金と異なる場合があります。</p>
        <p v-if="priceError" role="alert" class="text-warning">{{ priceError }}</p>
        <p v-if="quote" role="status">1ドル {{ quote.yen }} 円（{{ quote.date }}）。反映する単価を選び、内容を確認して設定を保存してください。</p>
        <div v-for="key in keys" :key="key" class="my-3">
          <strong>{{ key }}</strong>
          <div v-if="quote?.prices[key]" class="d-flex flex-wrap align-center ga-2 mt-1">
            <span class="meta">{{ quote.prices[key]!.source }}　入力 {{ quote.prices[key]!.input }} 円 ／ 出力 {{ quote.prices[key]!.output }} 円{{ quoteText(quote.prices[key]) }}</span>
            <v-btn size="small" variant="tonal" :disabled="saving" @click="applyPrice(key)">この単価を反映</v-btn>
          </div>
          <p v-else-if="quote" class="meta">公開単価が見つかりません。契約単価を手入力してください。</p>
          <div v-if="rates[key]" class="prices mt-2">
            <v-text-field v-model.number="rates[key]!.input" type="number" min="0" label="入力（円）" hide-details :disabled="saving" />
            <v-text-field v-model.number="rates[key]!.output" type="number" min="0" label="出力（円）" hide-details :disabled="saving" />
            <v-text-field v-model.number="rates[key]!.cached" type="number" min="0" label="キャッシュ入力（円・任意）" hide-details :disabled="saving" />
          </div>
        </div>
        <v-text-field v-model.number="budget" type="number" min="0" label="1依頼の概算予算（円、0で無制限）" :disabled="saving"
          persistent-hint hint="工程の区切りで予算到達・使用量不明なら追加のAI処理を止めます。進行中の呼び出しなどで超過する場合があります。" />
      </div>
      <p v-if="modelNotice" class="meta" role="status">
        {{ modelNotice }}
        <v-btn v-if="refetchable" size="small" variant="text" :loading="loading" @click="refresh()">再取得</v-btn>
      </p>
      <p v-if="!valid" class="text-warning">実装とレビューには異なるモデルを選び、利用できない担当モデルは選び直してください。</p>
      <p v-if="!automatic" class="meta">計画・テスト・レビュー・セキュリティ審査はCodex・Gemini・Claude・OpenAI互換APIに対応します。標準・高速・高品質のいずれかで実装に指定したモデルは候補から除きます。担当AIに仕様と変更依頼を送信し、テストとレビューには計画を、レビューにはソースの抜粋を、セキュリティ審査にはソース全体を分けて渡します。追加の利用料が発生する場合があります。</p>
      <p v-if="automatic" class="meta">テナントと利用者に許可された候補だけを使います。既定の担当が使えない場合や、開発チャットでセキュリティ審査と同じモデルを実装に選んだ場合は候補順で補い、実装とレビューに異なるモデルを確保できない場合は生成を停止します。</p>
      <p v-else class="meta">テナントの既定AIや利用権限によりいずれかを使えない場合、開発チャットには表示されません。</p>
    </template>
    <v-alert v-if="error" type="error" class="my-3">{{ error }}</v-alert>
    <v-btn class="mt-4" color="primary" :loading="saving" :disabled="!loaded || !valid" @click="save">設定を保存</v-btn>
    <span v-if="saved" class="ml-3" role="status">保存しました。開発チャットを開き直すと反映されます。</span>
  </section>
</template>

<style scoped>
/* 担当のモデルと思考の深さを並べる。狭い画面では縦に積む。 */
.role { display: grid; grid-template-columns: minmax(0, 1fr) minmax(9rem, 12rem); gap: var(--sp-3); align-items: start; }
.prices { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: var(--sp-3); }
@media (max-width: 600px) { .role { grid-template-columns: minmax(0, 1fr); } }
</style>
