<script setup lang="ts">
import { computed } from 'vue'
import SelectedModels from './SelectedModels.vue'
import type { GenerationChecks, ProjectInput } from '@/types'

const props = defineProps<{ checks?: GenerationChecks | null; spec?: ProjectInput }>()
const names = {
  sources: 'ファイル構成・構文', dependencies: '依存関係', types: 'TypeScript',
  build: '画面ビルド', tests: '自動テスト', api: 'API起動・応答',
  sqlite: 'SQLite初期化', postgres: 'PostgreSQL初期化', browser: 'ブラウザ初期表示',
}
const states = {
  simulated: '簡易描画のみ', passed: '合格', failed: '失敗', unavailable: '検査環境エラー', skipped: '未実施', not_applicable: '対象外',
}
const testing = computed(() => props.checks?.testing)
const testCases = computed(() => testing.value?.cases ?? [])
const independentState = computed(() => {
  if (testCases.value.some(c => c.state === 'failed')) return 'failed'
  if (!testCases.value.length || testCases.value.some(c => c.state !== 'passed')) return 'skipped'
  return 'passed'
})
const rows = computed(() => (Object.keys(names) as (keyof typeof names)[])
  .map(key => ({ key, title: names[key], state: props.checks?.[key] ?? 'skipped' }))
  .filter(row => row.state !== 'not_applicable'))
const passed = computed(() => rows.value.filter(row => row.state === 'passed').length)
const failed = computed(() => rows.value.filter(row => row.state === 'failed'))
const needsFix = computed(() => failed.value.length > 0 || independentState.value === 'failed'
  || props.checks?.security?.flags.includes('credential'))
const complete = computed(() => passed.value === rows.value.length && (!testing.value || independentState.value === 'passed'))
const review = computed(() => props.checks?.review)
const ai = computed(() => props.checks?.ai_review)
const selection = computed(() => props.checks?.selection)
const reasons: Record<string, string> = {
  ui: '画面や画像を中心とした依頼', data: 'データ設計を伴う依頼', logic: '処理やAPIの実装を重視',
  security: '認証や権限の確認を重視', scope: '変更範囲と検証量を重視', cost: '予算と単価を重視', general: '汎用的な実装と独立検証',
}
const execution = computed(() => props.checks?.execution)
const security = computed(() => props.checks?.security)
const audit = computed(() => props.checks?.security_ai)
const flags = computed(() => [...new Set([...(security.value?.flags ?? []), ...(audit.value?.findings?.flags ?? [])])])
const securityLabels: Record<string, string> = {
  credential: '秘密鍵・APIキーの埋め込み', forward_auth: '基盤の転送認証', raw_html: 'HTMLの直接表示',
  data_scope: 'データの共有範囲', sensitive_logging: '機密データのログ出力', external_data: '外部へのデータ送信',
  access_control: '権限の確認漏れ', injection: '命令文への入力の埋め込み', path_traversal: 'ファイルの場所の指定',
  ssrf: '接続先の指定', unsafe_execution: '安全でない実行・復元', file_upload: 'ファイルの受け取り', other: 'その他',
}
const severities = { critical: '緊急', high: '高', medium: '中', low: '低' }
const vulnerabilities = computed(() => audit.value?.findings?.issues ?? [])
const serious = computed(() => vulnerabilities.value.some(issue => issue.severity === 'critical' || issue.severity === 'high'))
const concerns = computed(() => flags.value.length + vulnerabilities.value.length)
const unread = computed(() => audit.value?.findings?.unreviewed_count ?? 0)
const stages: Record<string, string> = {
  selection: '担当選定', planning: '計画', coding: '実装・修復', testing: 'テスト作成', ai_review: 'レビュー', security_ai: 'セキュリティ審査',
}
const modes = { fast: '高速', standard: '標準', quality: '高品質', auto: '自動' }
const total = computed(() => Object.values(execution.value?.costs ?? {}).reduce((a, b) => a + b, 0))
const warnings = {
  shared: '共通のスタイルまたはVuetify設定の読み込みを確認してください。',
  font: '文字サイズにpx指定があります。共通の文字サイズと比較してください。',
  spacing: '余白にpx指定があります。共通の間隔と比較してください。',
}
const fieldNames = computed(() => {
  const spec = props.spec
  if (!spec) return []
  const names = spec.tables?.length
    ? spec.tables.flatMap(table => table.fields.map(field => table.name + ' ／ ' + field.name))
    : spec.fields.map(field => field.name)
  return names.length === review.value?.fields ? names : []
})
const needsReview = computed(() => review.value && (
  review.value.missing.length || review.value.unlinked.length || review.value.style.length
))
</script>

<template>
  <details v-if="checks" class="checks">
    <summary>
      <span class="chip chip--sm" :class="needsFix ? 'chip--danger' : complete ? 'chip--brand' : 'chip--warn'">
        {{ needsFix ? '要修正' : complete ? '検証済み' : '一部未検証' }}
      </span>
      <span>自動検査 {{ passed }}/{{ rows.length }} 合格</span>
      <span v-if="failed.length" class="issue">{{ failed.map(row => row.title).join('・') }}</span>
      <span v-if="testing" class="chip chip--sm"
        :class="independentState === 'failed' ? 'chip--danger' : independentState === 'passed' ? 'chip--brand' : 'chip--warn'">
        独立テスト {{ testing.cases ? testCases.filter(c => c.state === 'passed').length + '/' + testCases.length + ' 合格' : '作成未完了' }}
      </span>
      <span v-if="security" class="chip chip--sm"
        :class="security.flags.includes('credential') || serious ? 'chip--danger' : concerns || unread || (audit && !audit.findings) ? 'chip--warn' : ''">
        {{ security.flags.includes('credential') ? '公開用ビルド停止' : concerns ? 'セキュリティ要確認 ' + concerns + '件' : unread ? 'セキュリティ 一部未審査' : 'セキュリティ検査' }}
      </span>
      <span v-if="execution?.limited" class="chip chip--sm chip--warn">予算判定で停止</span>
      <span v-if="needsReview" class="chip chip--sm chip--warn">仕様・画面の確認事項あり</span>
      <span v-if="ai" class="chip chip--sm" :class="{ 'chip--warn': !ai.findings || ai.findings.issues.length }">
        AIレビュー {{ ai.findings ? '指摘 ' + ai.findings.issues.length + '件' : '未完了' }}
      </span>
    </summary>
    <section v-if="execution" class="review">
      <template v-if="selection">
        <SelectedModels :selection="selection" />
        <p>{{ selection.reason ? reasons[selection.reason] : '選定できなかったため既定の担当を使用しました。' }}</p>
      </template>
      <strong v-else>生成モード　{{ modes[execution.mode] }}</strong>
      <p v-if="execution.approval === 'approved'">計画承認済み</p>
      <p v-if="execution.repair === 'applied'">レビュー後に自動修復を実施しました。</p>
      <p v-if="execution.repair === 'failed'">修復を採用できず、修正前の版を保存しました。</p>
      <template v-if="Object.keys(execution.costs).length">
        <strong>概算料金　{{ total.toFixed(4) }} 円</strong>
        <div v-for="(amount, key) in execution.costs" :key="key">{{ stages[key] }}　{{ amount.toFixed(4) }} 円</div>
      </template>
      <p v-if="execution.unknown">使用量が不明な工程は概算に含まれません。</p>
      <p v-if="execution.limited">概算予算（{{ execution.budget }}円）に到達したか、使用量が不明なため追加のAI処理を停止しました。</p>
    </section>
    <section v-if="security" class="review">
      <strong>セキュリティ検査</strong>
      <p v-if="security.flags.includes('credential')" class="issue">秘密値の候補を削除してから公開用ビルドをやり直してください。</p>
      <p v-if="audit">AI審査（{{ audit.model }}）　{{ !audit.findings ? '未完了' : unread ? '一部未審査' : '完了' }}
        <span v-if="audit.findings?.files" class="meta">　対象 {{ audit.findings.files }} ファイル</span></p>
      <div v-if="unread">
        <p class="issue">次の{{ unread }}ファイルは、審査できていない部分があります。人の目で確認してください。</p>
        <ul>
          <li v-for="path in audit?.findings?.unreviewed" :key="path">{{ path }}</li>
        </ul>
        <p v-if="unread > (audit?.findings?.unreviewed.length ?? 0)" class="meta">ほか {{ unread - (audit?.findings?.unreviewed.length ?? 0) }} ファイル</p>
      </div>
      <ul v-if="vulnerabilities.length" class="vulnerabilities">
        <li v-for="(issue, index) in vulnerabilities" :key="index">
          <span class="chip chip--sm" :class="issue.severity === 'critical' || issue.severity === 'high' ? 'chip--danger' : issue.severity === 'medium' ? 'chip--warn' : ''">
            重大度 {{ severities[issue.severity] }}
          </span>
          <strong>　{{ securityLabels[issue.category] ?? 'その他' }}</strong>
          <p v-if="issue.file || issue.place" class="meta">{{ [issue.file, issue.place].filter(Boolean).join('　') }}</p>
          <p>{{ issue.problem }}</p>
          <p>影響　{{ issue.impact }}</p>
          <p>直し方　{{ issue.fix }}</p>
        </li>
      </ul>
      <ul v-if="flags.length">
        <li v-for="flag in flags" :key="flag">{{ securityLabels[flag] }}を確認してください。</li>
      </ul>
      <p v-if="!concerns">{{ audit && !audit.findings ? 'ローカル検査での指摘はありません。' : '実施した範囲で指摘はありません。' }}</p>
      <p class="meta">ローカル検査は秘密値のパターン、転送認証の記述、HTMLの直接表示を照合します。<template v-if="audit">AI審査はコードを読んだ参考意見で、安全を保証するものではありません。</template></p>
    </section>
    <section v-if="testing" class="review">
      <strong>独立テスト（{{ testing.model }}）</strong>
      <span v-if="testing.usage.total_tokens != null" class="meta">　{{ testing.usage.total_tokens.toLocaleString() }} トークン</span>
      <p v-if="!testing.cases">テストを作成できませんでした。</p>
      <ul v-else>
        <li v-for="(item, index) in testCases" :key="index">
          <strong :class="{ issue: item.state === 'failed' }">{{ item.state === 'unavailable' ? '確認不可' : states[item.state] }}</strong>
          <span v-if="item.failed_step">（手順{{ item.failed_step }}）</span>
          {{ item.mode === 'api' ? 'API' : '簡易画面' }} ／ {{ item.title }}
        </li>
      </ul>
      <p class="meta">AIが作ったケースを一時環境で検査します。画面は簡易描画で確認します。失敗時は期待結果が仕様に合っているかも確認してください。</p>
    </section>
    <section v-if="ai" class="review">
      <strong>独立レビュー（{{ ai.model }}）</strong>
      <span v-if="ai.usage.total_tokens != null" class="meta">　{{ ai.usage.total_tokens.toLocaleString() }} トークン</span>
      <p v-if="!ai.findings">レビューを完了できませんでした。</p>
      <ul v-else-if="ai.findings.issues.length">
        <li v-for="(issue, index) in ai.findings.issues" :key="index">{{ issue }}</li>
      </ul>
      <p v-else>確認した範囲で指摘はありません。</p>
      <p v-if="ai.shortened" class="meta">長い{{ ai.shortened }}ファイルは、途中までの内容で確認しました。</p>
      <p class="meta">仕様とソースの抜粋に基づくAIの参考意見です。自動検査の合否には影響しません。</p>
    </section>
    <dl>
      <div v-for="row in rows" :key="row.key">
        <dt>{{ row.title }}</dt>
        <dd :class="{ issue: row.state === 'failed' }">{{ states[row.state] }}</dd>
      </div>
    </dl>
    <section v-if="review" class="review">
      <strong>仕様・画面の照合</strong>
      <p v-if="review.fields">画面コードにある項目名　{{ review.fields - review.missing.length }} / {{ review.fields }}</p>
      <p v-else>照合するデータ項目の指定なし</p>
      <details v-if="review.missing.length">
        <summary>見つからない項目名（{{ review.missing.length }}件）</summary>
        <ul>
          <li v-for="n in review.missing" :key="n">{{ fieldNames[n - 1] || '生成時の項目 ' + n }}</li>
        </ul>
      </details>
      <p v-if="review.requirements">番号が対応するテストのある要件　{{ review.requirements - review.unlinked.length }} / {{ review.requirements }}</p>
      <details v-if="review.unlinked.length">
        <summary>対応するテストが見つからない要件（{{ review.unlinked.length }}件）</summary>
        <ul>
          <li v-for="n in review.unlinked" :key="n">要件 {{ n }}　{{ spec?.requirements?.[n - 1] }}</li>
        </ul>
      </details>
      <ul v-if="review.style.length">
        <li v-for="warning in review.style" :key="warning">{{ warnings[warning] }}</li>
      </ul>
      <p class="meta">ソース内の名称とテスト番号を照合しました。項目の動作や業務要件の充足はプレビューで確認してください。</p>
    </section>
    <p v-if="checks.browser === 'simulated'" class="meta">簡易描画で画面の内容を確認しました。実ブラウザでの表示は未検証です。</p>
    <p class="meta">起動・初期表示の検査は一時環境で行います。業務データや外部サービスは使用しません。</p>
  </details>
  <span v-else class="meta">自動検査の記録なし</span>
</template>

<style scoped>
.checks { font-size: var(--fs-sm); }
summary { cursor: pointer; line-height: var(--lh-normal); }
summary span { margin-inline-end: var(--sp-2); }
dl { margin-block: var(--sp-2); }
dl > div { display: flex; justify-content: space-between; flex-wrap: wrap; gap: var(--sp-2);
  padding-block: var(--sp-1); border-bottom: 1px solid var(--border-subtle); }
dd { margin: 0; font-weight: var(--fw-medium); }
.issue { color: var(--text-danger); }
.review { display: grid; gap: var(--sp-2); margin-block: var(--sp-3); overflow-wrap: anywhere; }
.review ul { padding-inline-start: var(--sp-5); max-height: 14rem; overflow-y: auto; }
.review li + li { margin-top: var(--sp-1); }
.review .vulnerabilities { max-height: 28rem; }
.vulnerabilities li + li { margin-top: var(--sp-3); }
.review summary { text-decoration: underline; text-underline-offset: 0.2em; }
</style>
