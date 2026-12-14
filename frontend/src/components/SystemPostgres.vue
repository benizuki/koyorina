<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/composables/useApi'

const path = '/api/system/postgres-instances'
const environments = [{ title: '開発用（プレビュー）', value: 'preview' }, { title: '本番用（公開）', value: 'published' }]
type TlsMode = 'verify-full' | 'prefer' | 'disable'
const tlsModes: { title: string; value: TlsMode }[] = [
  { title: '証明書を検証（verify-full）', value: 'verify-full' },
  { title: 'TLS を優先（prefer）', value: 'prefer' },
  { title: 'TLS を使わない（disable）', value: 'disable' },
]
type Instance = { tls_enabled: boolean; tls_prefer: boolean; id: string; name: string; environment: string; host: string; address: string; port: number; admin_user: string }
const instances = ref<Instance[]>([])
const empty = () => ({ name: '', tls_enabled: true, tls_prefer: false, environment: 'preview', host: '', address: '', port: 5432, admin_user: '', password: '' })
const editing = ref<string>()
const form = ref(empty()), adding = ref(false), busy = ref(false), error = ref('')
const testing = ref(false), probeMessage = ref(''), probeOk = ref(false)
const selectedInstance = computed(() => instances.value.find(row => row.id === editing.value))
function modeOf({ tls_enabled, tls_prefer }: Pick<Instance, 'tls_enabled' | 'tls_prefer'>): TlsMode {
  if (!tls_enabled) return 'disable'
  return tls_prefer ? 'prefer' : 'verify-full'
}
const tlsMode = computed<TlsMode>({
  get: () => modeOf(form.value),
  set(mode) {
    form.value.tls_enabled = mode !== 'disable'
    form.value.tls_prefer = mode === 'prefer'
  },
})
const tlsHint = computed(() => {
  if (tlsMode.value === 'prefer') return '証明書を検証せず、TLS 接続に失敗すると平文接続を試みます。'
  if (tlsMode.value === 'disable') return 'この接続の通信は暗号化されません。'
  return ''
})
const serviceAddress = computed(() => form.value.address.endsWith('.svc'))
watch(serviceAddress, service => { if (service) form.value.host = '' })
const needsPassword = computed(() => {
  const row = selectedInstance.value
  return !row || form.value.address !== row.address || form.value.port !== row.port
    || (form.value.host || form.value.address).toLowerCase() !== row.host
})
watch(form, () => { probeMessage.value = '' }, { deep: true })
async function testConnection() {
  if (testing.value || busy.value) return
  testing.value = true; probeMessage.value = ''; error.value = ''
  try {
    const { host, address, port, admin_user, password, tls_enabled, tls_prefer } = form.value
    const endpoint = editing.value ? path + '/' + editing.value + '/test' : path + '/test'
    await api(endpoint, 'POST', { host, address, port, admin_user, password: password || null, tls_enabled, tls_prefer })
    probeOk.value = true
    if (tls_prefer) {
      probeMessage.value = '接続と認証に成功しました。'
    } else {
      probeMessage.value = tls_enabled ? 'TLS接続と認証に成功しました。' : 'TLSなしで接続し、認証に成功しました。'
    }
  } catch (e) {
    probeOk.value = false; probeMessage.value = (e as Error).message
  } finally { testing.value = false }
}
onMounted(async () => {
  try { instances.value = await api<Instance[]>(path) }
  catch (e) { error.value = (e as Error).message }
})
function start(row?: Instance) {
  editing.value = row?.id
  form.value = row ? { ...row, host: row.host === row.address ? '' : row.host, password: '' } : empty()
  error.value = ''; adding.value = true
}
async function save() {
  busy.value = true; error.value = ''
  try {
    if (editing.value) {
      const updated = await api<Instance>(path + '/' + editing.value, 'PATCH', {
        host: form.value.host, address: form.value.address, port: form.value.port, tls_enabled: form.value.tls_enabled,
        tls_prefer: form.value.tls_prefer,
        name: form.value.name, admin_user: form.value.admin_user, password: form.value.password || null })
      instances.value = instances.value.map(i => i.id === updated.id ? updated : i)
    } else {
      instances.value.push(await api<Instance>(path, 'POST', form.value))
    }
    form.value = empty(); adding.value = false
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>
<template>
  <v-card title="PostgreSQL インスタンス">
    <v-card-text class="pg-section">
      <p>開発用と本番用に別々のインスタンスを登録します。</p>
      <v-alert v-if="error" type="error">{{ error }}</v-alert>
      <v-table><thead><tr><th>インスタンス名</th><th>用途</th><th>接続先</th><th>TLS モード</th><th>TLS 証明書のホスト名</th><th>操作</th></tr></thead>
        <tbody><tr v-for="row in instances" :key="row.id"><td>{{ row.name }}</td>
          <td>{{ row.environment === 'preview' ? '開発用' : '本番用' }}</td><td>{{ row.address }}:{{ row.port }}</td><td>{{ modeOf(row) }}</td><td>{{ modeOf(row) === 'verify-full' ? row.host : "—" }}</td><td><v-btn variant="text" size="small" :disabled="adding" @click="start(row)">編集</v-btn></td></tr>
          <tr v-if="!instances.length"><td colspan="6">登録済みのインスタンスはありません。</td></tr></tbody>
      </v-table>
      <v-btn v-if="!adding" variant="outlined" @click="start()">インスタンスを追加</v-btn>
      <form v-else @submit.prevent="save">
        <fieldset class="pg-form" :disabled="testing || busy">
          <v-text-field v-model.trim="form.name" label="インスタンス名（表示用）" required maxlength="80" />
          <v-select v-model="form.environment" label="用途" :disabled="!!editing || testing || busy" :items="environments" />
          <v-text-field v-model.trim="form.address" label="接続先（Service名または IPv4）" hint="例：postgresql.postgresql-dev.svc または 192.168.110.70" persistent-hint required />
          <v-text-field v-model.number="form.port" label="TCP ポート" required type="number" min="1" max="65535" />
          <v-select v-model="tlsMode" label="TLS モード" :items="tlsModes" :hint="tlsHint" persistent-hint />
          <v-text-field v-if="tlsMode === 'verify-full' && !serviceAddress" v-model.trim="form.host" label="TLS 証明書のホスト名（任意）"
            hint="空欄の場合は接続先のIPv4で証明書を照合します。" persistent-hint />
          <v-text-field v-model.trim="form.admin_user" label="DB・ロール作成用ユーザー" required />
          <v-text-field v-model="form.password" :label="editing && !needsPassword ? 'パスワード（空欄で保持）' : 'パスワード'"
            :hint="editing && needsPassword ? '接続先を変更するときはパスワードを再入力してください。' : ''"
            persistent-hint type="password" autocomplete="new-password" :required="needsPassword" />
        <v-alert v-if="probeMessage" class="pg-result" :type="probeOk ? 'success' : 'error'" role="status">{{ probeMessage }}</v-alert>
        <div class="pg-actions">
          <v-btn type="button" variant="outlined" :loading="testing" :disabled="busy || !form.address || !form.port || !form.admin_user || (needsPassword && !form.password)" @click="testConnection">接続テスト</v-btn>
          <v-btn :disabled="testing" type="submit" color="primary" :loading="busy">{{ editing ? '保存' : '登録' }}</v-btn>
          <v-btn variant="text" :disabled="busy" @click="adding = false; form = empty()">キャンセル</v-btn></div>
        </fieldset>
      </form>
    </v-card-text>
  </v-card>
</template>
<style scoped>
.pg-section, .pg-form { display: grid; gap: var(--sp-5); }
.pg-section > .v-btn { justify-self: start; }
.pg-form { gap: var(--form-row-gap) var(--form-column-gap); width: 100%; max-width: 56rem; align-items: start; border: 0; padding: 0; margin: 0; min-width: 0; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.pg-wide, .pg-result { grid-column: 1 / -1; }
.pg-actions { flex-wrap: wrap; grid-column: 1 / -1; display: flex; gap: var(--sp-3); }
@media (max-width: 700px) {
  .pg-form { grid-template-columns: minmax(0, 1fr); }
}
</style>
