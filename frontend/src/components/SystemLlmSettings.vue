<script setup lang="ts">
import { ref, watch } from 'vue'
import SystemGenerationRoles from './SystemGenerationRoles.vue'
import SystemGemini from '@/components/SystemGemini.vue'
import SystemLlmProvider from '@/components/SystemLlmProvider.vue'
import SystemCodexKey from '@/components/SystemCodexKey.vue'
import type { TenantLlm } from '@/composables/useTenantLlm'

// 生成AIごとにタブを分ける。どのタブも「保存するまでは環境の設定のまま」で揃えている。
// tenant を渡すと、そのテナントの設定（無ければシステムの既定を使う）を扱う。
const props = defineProps<{ tenant?: TenantLlm }>()
const preferred = ref<import('@/types').AIProvider | null>(null)
watch(() => props.tenant?.state.value?.default_provider, value => { preferred.value = value ?? null }, { immediate: true })
const providers = [
  { title: '用途ごとの既定を使う', value: null }, { title: 'Codex', value: 'codex' },
  { title: 'Gemini', value: 'gemini' }, { title: 'Claude', value: 'claude' },
  { title: 'Antigravity', value: 'antigravity' }, { title: 'OpenAI互換API', value: 'openai_compatible' },
]
const tab = ref<'gemini' | 'antigravity' | 'openai-compatible' | 'claude' | 'codex' | 'roles'>('gemini')
</script>

<template>
  <v-card :class="{ 'pa-6': !tenant }" :border="!tenant" :flat="!!tenant">
    <h2 v-if="!tenant" class="page-title">生成AIの設定</h2>
    <div v-if="tenant?.state.value" class="default-ai">
      <v-select v-model="preferred" label="テナントの既定AI" :items="providers" persistent-hint
        hint="目的の下書き、要件ヒアリング、ZIPからの仕様作成、アプリの生成と変更に使います。PDF読取・音声入力はGemini専用です。" />
      <v-btn :disabled="preferred === tenant.state.value.default_provider" :loading="tenant.saving.value"
        @click="tenant.saveDefault(preferred)">既定AIを保存</v-btn>
    </div>
    <v-tabs v-model="tab" color="primary" density="comfortable" class="my-3 llm-tabs">
      <v-tab value="gemini" prepend-icon="mdi-google">Gemini</v-tab>
      <v-tab value="antigravity" prepend-icon="mdi-rocket-launch-outline">Antigravity</v-tab>
      <v-tab value="openai-compatible" prepend-icon="mdi-api">OpenAI互換API</v-tab>
      <v-tab value="claude" prepend-icon="mdi-asterisk">Claude</v-tab>
      <v-tab value="codex" prepend-icon="mdi-key-outline">Codex</v-tab>
      <v-tab v-if="!tenant" value="roles" prepend-icon="mdi-account-group-outline">マルチモデル</v-tab>
    </v-tabs>
    <SystemGenerationRoles v-if="tab === 'roles' && !tenant" />
    <SystemGemini v-else-if="tab === 'gemini'" :tenant="tenant" />
    <SystemCodexKey v-else-if="tab === 'codex'" :tenant="tenant" />
    <SystemLlmProvider v-else-if="tab !== 'roles'" :key="tab" :kind="tab" :tenant="tenant" />
  </v-card>
</template>

<style scoped>
/* 製品名は大文字に変えない（Vuetify の既定は大文字）。 */
.default-ai { display: flex; align-items: flex-start; flex-wrap: wrap; gap: var(--sp-4); margin: var(--sp-5) 0; }
.default-ai .v-select { flex: 1 1 300px; }
.llm-tabs :deep(.v-tab) { text-transform: none; letter-spacing: normal; }
</style>
