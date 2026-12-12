<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/composables/useApi'
const props = defineProps<{ projectId: string; environment: 'preview' | 'published' }>()
type Instance = { id: string; name: string; database: string | null; target_id: string | null }
type State = { app_slug: string | null; instances: Instance[]; active_id: string | null; prepared_id: string | null; pending: boolean }
const path = computed(() => `/api/projects/${props.projectId}/databases/${props.environment}`)
const state = ref<State>(), selected = ref('sqlite')
const busy = ref(false), error = ref(''), message = ref(''), confirmed = ref(false)
const choices = computed(() => [{ title: 'SQLite', value: 'sqlite' }, ...(state.value?.instances ?? []).map(i => ({ title: 'PostgreSQL ／ ' + i.name, value: i.id }))])
const instance = computed(() => state.value?.instances.find(i => i.id === selected.value))
const needsName = computed(() => !!instance.value && !instance.value.database && !state.value?.app_slug)
function describe(id: string | null) {
  const item = state.value?.instances.find(i => i.target_id === id && id !== null)
  return item ? `${item.name} ／ ${item.database}` : 'SQLite'
}
function show(value: State) {
  state.value = value
  const id = value.pending ? value.prepared_id : value.active_id
  selected.value = id ? value.instances.find(i => i.target_id === id)?.id ?? 'sqlite' : 'sqlite'
  confirmed.value = false
}
watch(path, async (url, _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  state.value = undefined; error.value = ''; message.value = ''
  try { const result = await api<State>(url); if (current) show(result) }
  catch (e) { if (current) error.value = (e as Error).message }
}, { immediate: true })
async function save(apply: boolean) {
  if (!state.value) return
  busy.value = true; error.value = ''; message.value = ''
  const url = path.value
  try {
    const result = apply
      ? await api<State>(url + '/apply', 'POST', { prepared_id: state.value.prepared_id, active_id: state.value.active_id })
      : await api<State>(url, 'PUT', { instance_id: instance.value?.id ?? null })
    if (url === path.value) {
      show(result)
      message.value = apply ? '次の起動から選択したDBを使用します。' : '接続先を準備しました。'
    }
  } catch (e) { if (url === path.value) error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>
<template>
  <v-card variant="flat" :title="environment === 'preview' ? 'プレビューのデータベース' : '公開データベース'">
    <v-card-text class="database-fields">
      <v-alert v-if="error" type="error">{{ error }}</v-alert>
      <v-alert v-if="message" type="success">{{ message }}</v-alert>
      <template v-if="state">
        <p>起動時の接続先：<strong>{{ describe(state.active_id) }}</strong></p>
        <form class="database-fields" @submit.prevent="save(false)">
          <v-select v-model="selected" label="データベース" :items="choices" :disabled="busy" />
          <v-alert v-if="needsName" type="info" variant="tonal">
            プロジェクトの「公開」タブでアプリ識別名を設定してから、この画面を開き直してください。
          </v-alert>
          <p v-else-if="instance?.database" class="meta">DB名　<code>{{ instance.database }}</code></p>
          <p v-else-if="instance" class="meta">新しいDB名　<code>{{ state.app_slug }}_{{ environment === 'preview' ? 'dev' : 'prod' }}_xxxxxx</code>（末尾の6桁は自動採番）</p>
          <v-btn type="submit" variant="outlined" :disabled="busy || needsName">接続先を準備</v-btn>
        </form>
        <div v-if="state.pending" class="database-fields">
          <p>切り替え先：<strong>{{ describe(state.prepared_id) }}</strong></p>
          <v-checkbox v-model="confirmed" hide-details label="必要なデータの移行が完了した、または新しいDBで開始する" />
          <v-btn color="primary" :disabled="busy || !confirmed" @click="save(true)">接続先を切り替える</v-btn>
        </div>
      </template>
    </v-card-text>
    <v-card-actions v-if="$slots.actions"><slot name="actions" /></v-card-actions>
  </v-card>
</template>
<style scoped>
.database-fields { display: grid; gap: var(--sp-5); min-width: 0; }
.database-fields .v-btn { justify-self: start; }
</style>
