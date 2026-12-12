<script setup lang="ts">
import { computed } from 'vue'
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
const rows = computed(() => (Object.keys(names) as (keyof typeof names)[])
  .map(key => ({ key, title: names[key], state: props.checks?.[key] ?? 'skipped' }))
  .filter(row => row.state !== 'not_applicable'))
const passed = computed(() => rows.value.filter(row => row.state === 'passed').length)
const failed = computed(() => rows.value.filter(row => row.state === 'failed'))
const complete = computed(() => passed.value === rows.value.length)
const review = computed(() => props.checks?.review)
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
      <span class="chip chip--sm" :class="failed.length ? 'chip--danger' : complete ? 'chip--brand' : 'chip--warn'">
        {{ failed.length ? '要修正' : complete ? '検証済み' : '一部未検証' }}
      </span>
      <span>自動検査 {{ passed }}/{{ rows.length }} 合格</span>
      <span v-if="failed.length" class="issue">{{ failed.map(row => row.title).join('・') }}</span>
      <span v-if="needsReview" class="chip chip--sm chip--warn">仕様・画面の確認事項あり</span>
    </summary>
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
.review summary { text-decoration: underline; text-underline-offset: 0.2em; }
</style>
