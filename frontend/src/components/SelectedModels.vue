<script setup lang="ts">
import type { GenerationChecks } from '@/types'

defineProps<{ selection: NonNullable<GenerationChecks['selection']> }>()
const roles = { planner: '計画', coder: '実装', tester: '独立テスト', reviewer: 'レビュー', security: 'セキュリティ審査' } as const
</script>

<template>
  <div class="meta my-2">
    <strong>AIおまかせ　選定担当 {{ selection.model }}</strong>
    <template v-for="(label, key) in roles" :key="key">
      <p v-if="selection[key]">
        {{ label }}　{{ selection[key].model }}（思考レベル {{ selection.efforts?.[key]?.toUpperCase() ?? 'モデル既定' }}）
      </p>
    </template>
  </div>
</template>
