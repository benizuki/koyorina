<script setup lang="ts">
import { computed } from 'vue'
import type { PlanningResult } from '@/types'

const props = defineProps<{ result: PlanningResult }>()
const plan = computed(() => props.result.plan)
const sections = computed(() => [
  { title: '画面・遷移', items: plan.value?.screens },
  { title: 'データ設計', items: plan.value?.data },
  { title: 'API設計', items: plan.value?.apis },
  { title: '実装・検証の手順', items: plan.value?.tasks },
].filter(section => section.items?.length))
</script>

<template>
  <details class="plan">
    <summary>
      <strong>実装計画</strong>
      <span v-if="plan">　要件 {{ plan.requirements.length }}件 ／ 手順 {{ plan.tasks.length }}件</span>
      <span v-else class="chip chip--sm chip--warn">計画を省略</span>
      <span class="meta">　{{ result.model }}</span>
    </summary>
    <p v-if="result.usage.total_tokens != null" class="meta">{{ result.usage.total_tokens.toLocaleString() }} トークン</p>
    <template v-if="plan">
      <p class="meta">実装前にAIが作成した計画です。受け入れ条件は動作確認の目安です。</p>
      <h4>要件と受け入れ条件</h4>
      <dl>
        <div v-for="(item, index) in plan.requirements" :key="index">
          <dt><strong>REQ-{{ String(index + 1).padStart(3, '0') }}</strong>　{{ item.statement }}</dt>
          <dd>{{ item.acceptance }}</dd>
        </div>
      </dl>
      <section v-for="section in sections" :key="section.title">
        <h4>{{ section.title }}</h4>
        <ol>
          <li v-for="(item, index) in section.items" :key="index">{{ item }}</li>
        </ol>
      </section>
    </template>
    <p v-else>計画を作成できなかったため、仕様と依頼内容を直接実装担当に渡しました。</p>
  </details>
</template>

<style scoped>
.plan { font-size: var(--fs-sm); line-height: var(--lh-normal); overflow-wrap: anywhere; }
summary { cursor: pointer; }
h4 { margin: var(--sp-3) 0 var(--sp-1); }
dl > div { border-inline-start: 2px solid var(--ink-4); padding-inline-start: var(--sp-3); margin-block: var(--sp-2); }
dd { margin: var(--sp-1) 0 0; }
ol { padding-inline-start: 1.6em; }
</style>
