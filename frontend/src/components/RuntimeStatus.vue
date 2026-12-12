<script setup lang="ts">
import { computed } from 'vue'
import type { GeneratorRuntime } from '@/types'

const props = defineProps<{
  rows: { key: string; name: string; runtime?: GeneratorRuntime }[]
  failed: boolean
  noTenant: boolean
}>()

const states = {
  running: { label: '稼働中', icon: 'mdi-check-circle', tone: 'brand' },
  starting: { label: '起動待ち', icon: 'mdi-progress-clock', tone: 'warn' },
  stopped: { label: '停止中', icon: 'mdi-stop-circle-outline', tone: 'neutral' },
  partial: { label: '一部停止', icon: 'mdi-pause-circle-outline', tone: 'warn' },
  error: { label: 'エラー', icon: 'mdi-alert-circle', tone: 'danger' },
  missing: { label: '所属なし', icon: 'mdi-account-off-outline', tone: 'danger' },
  checking: { label: '確認中', icon: 'mdi-dots-horizontal-circle-outline', tone: 'neutral' },
  failed: { label: '取得失敗', icon: 'mdi-cloud-alert-outline', tone: 'danger' },
  unavailable: { label: '利用不可', icon: 'mdi-minus-circle-outline', tone: 'neutral' },
}

function stateOf(runtime?: GeneratorRuntime): keyof typeof states {
  if (props.failed) return 'failed'
  if (!runtime) return 'checking'
  if (props.noTenant && runtime.state === 'stopped') return 'missing'
  return runtime.state
}

const items = computed(() => props.rows.map(row => ({ ...row, state: stateOf(row.runtime) })))
// 共有Podは複数のAIに含まれるため、台数を足さずに優先度で見出しを決める。
const summary = computed(() => {
  const current = new Set(items.value.map(row => row.state))
  for (const key of ['failed', 'error', 'missing', 'starting', 'checking'] as const) {
    if (current.has(key)) return states[key]
  }
  if (current.has('stopped')) return current.has('running') ? states.partial : states.stopped
  return states.running
})
</script>

<template>
  <v-menu location="bottom end" :offset="8" :close-on-content-click="false">
    <template #activator="{ props: trigger }">
      <v-btn v-bind="trigger" variant="text" class="status-button" :class="summary.tone"
        :aria-label="'AI稼働状況、' + summary.label">
        <v-icon :icon="summary.icon" size="17" />
        <span>AI {{ summary.label }}</span>
        <v-icon icon="mdi-chevron-down" size="16" class="chevron" />
      </v-btn>
    </template>
    <v-card class="runtime-menu" border>
      <div class="heading">
        <h2>AI稼働状況</h2>
        <span>5秒ごとに更新</span>
      </div>
      <p v-if="failed" class="tip tip--danger" role="status">稼働状況を取得できません。自動で再確認します。</p>
      <template v-else>
        <table aria-label="AIごとの生成Podの稼働状況">
          <thead><tr><th>AI</th><th>状態</th><th>稼働中</th><th>起動待ち</th><th>エラー</th></tr></thead>
          <tbody>
            <tr v-for="item in items" :key="item.key">
              <th scope="row">{{ item.name }}</th>
              <td>
                <span class="badge" :class="states[item.state].tone">
                  <v-icon :icon="states[item.state].icon" size="16" />
                  {{ states[item.state].label }}
                </span>
              </td>
              <td :class="{ brand: item.runtime?.running }"><span>稼働中 </span>{{ item.runtime?.running ?? '—' }}</td>
              <td :class="{ warn: item.runtime?.starting }"><span>起動待ち </span>{{ item.runtime?.starting ?? '—' }}</td>
              <td :class="{ danger: item.runtime?.errors }"><span>エラー </span>{{ item.runtime?.errors ?? '—' }}</td>
            </tr>
          </tbody>
        </table>
        <p v-if="items.some(item => item.state === 'missing')" class="tip tip--warn">
          所属テナントがないため生成環境を起動できません。管理者に確認してください。
        </p>
      </template>
    </v-card>
  </v-menu>
</template>

<style scoped>
.status-button.v-btn { padding-inline: var(--sp-2); font-size: var(--fs-sm); }
.status-button :deep(.v-btn__content) { gap: var(--sp-1); }
.runtime-menu { width: min(30rem, calc(100vw - var(--sp-8))); padding: var(--sp-4); container-type: inline-size; }
.heading { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--sp-3); }
.heading h2 { font-size: var(--fs-lg); }
.heading span { color: var(--ink-3); font-size: var(--fs-xs); }
table { width: 100%; table-layout: fixed; border-collapse: collapse; font-size: var(--fs-sm); }
th, td { padding: var(--sp-3) 0; text-align: center; font-variant-numeric: tabular-nums; }
thead th { font-weight: var(--fw-medium); color: var(--ink-3); padding-block: var(--sp-2); white-space: nowrap; }
th:first-child { width: 30%; text-align: left; overflow-wrap: anywhere; }
th:nth-child(2) { width: 25%; }
tbody tr { border-top: 1px solid var(--border-default); }
tbody th { font-size: var(--fs-md); font-weight: var(--fw-medium); }
td { color: var(--ink-3); white-space: nowrap; }
td:not(:nth-child(2)) span { display: none; }
.badge { display: inline-flex; align-items: center; gap: var(--sp-1); padding: var(--sp-1) var(--sp-2);
  border-radius: var(--radius-pill); font-size: var(--fs-sm); }
.brand { color: var(--text-brand); }
.warn { color: var(--text-warn); }
.danger { color: var(--text-danger); }
.neutral { color: var(--ink-3); }
.badge.brand { background: var(--surface-accent); }
.badge.warn { background: var(--surface-warn); }
.badge.danger { background: var(--surface-danger); }
.badge.neutral { background: var(--surface-muted); }
@container (max-width: 24rem) {
  table, tbody { display: block; }
  thead { display: none; }
  tbody tr { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); row-gap: var(--sp-2);
    align-items: center; padding-block: var(--sp-3); }
  th, td { padding: 0; }
  th:first-child { width: auto; grid-column: span 2; }
  td:nth-child(2) { justify-self: end; }
  td:nth-child(3) { text-align: left; }
  td:last-child { text-align: right; }
  td:not(:nth-child(2)) span { display: inline; font-size: var(--fs-xs); }
}
@media (max-width: 600px) {
  .status-button.v-btn { padding-inline: var(--sp-1); font-size: var(--fs-xs); }
  .chevron { display: none; }
}
</style>
