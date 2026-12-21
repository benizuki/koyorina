<script setup lang="ts">
import { computed } from 'vue'

/** 担当ごとの思考の深さ。空文字は、個別に指定しない（自動、またはモデル既定）。 */
const props = defineProps<{ role: string; levels: string[]; automatic?: boolean; disabled?: boolean }>()
const level = defineModel<string>({ default: '' })
const items = computed(() => [
  { title: props.automatic ? '自動' : 'モデル既定', value: '' },
  ...props.levels.map(value => ({ title: value.toUpperCase(), value })),
])
</script>

<template>
  <v-select v-model="level" :items="items" label="思考の深さ" :aria-label="role + 'の思考の深さ'"
    :disabled="disabled || !levels.length" hide-details="auto"
    :hint="levels.length ? '' : 'このモデルでは変更できません。'" :persistent-hint="!levels.length" />
</template>
