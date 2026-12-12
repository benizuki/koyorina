<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '@/composables/useApi'

type Environment = 'preview' | 'published'
type Destination = { cidr: string; port: number | null }
type Settings = { destinations: Destination[] }
type Catalog = { projects: { id: string; name: string; tenant: string }[]; environments: Environment[] }
const root = '/api/system/app-egress'
const names = { preview: 'プレビュー', published: '公開' }
const catalog = ref<Catalog>()
const project = ref<string>()
const environment = ref<Environment>()
const form = ref<Settings>()
type Edit = { index: number | null; destination: Destination }
const edit = ref<Edit>()
const removing = ref<number>()
const saving = ref(false), error = ref(''), message = ref('')
const path = computed(() => project.value && environment.value ? `${root}/${project.value}/${environment.value}` : '')
const projects = computed(() => catalog.value?.projects.map(p => ({ title: `${p.tenant} ／ ${p.name}`, value: p.id })))
const environments = computed(() => catalog.value?.environments.map(e => ({ title: names[e], value: e })))

onMounted(async () => {
  try {
    catalog.value = await api<Catalog>(root)
    environment.value = catalog.value.environments[0]
  } catch (e) { error.value = e instanceof Error ? e.message : '設定を取得できません。' }
})
watch(path, async (url, _, onCleanup) => {
  let current = true
  onCleanup(() => { current = false })
  form.value = undefined
  edit.value = undefined
  removing.value = undefined
  error.value = ''; message.value = ''
  if (!url) return
  try {
    const settings = await api<Settings>(url)
    if (current) form.value = settings
  } catch (e) { if (current) error.value = e instanceof Error ? e.message : '通信先を取得できません。' }
})
function beginEdit(index: number | null) {
  if (!form.value) return
  edit.value = { index, destination: index === null ? { cidr: '', port: 443 } : { ...form.value.destinations[index] } }
  error.value = ''; message.value = ''
}
async function save(destinations: Destination[]) {
  saving.value = true; error.value = ''; message.value = ''
  try {
    form.value = await api<Settings>(path.value, 'PUT', { destinations })
    edit.value = undefined
    removing.value = undefined
    message.value = '通信先の設定を反映しました。'
  } catch (e) { error.value = e instanceof Error ? e.message : '通信先を保存できません。' }
  finally { saving.value = false }
}
function saveEdit() {
  if (!form.value || !edit.value || saving.value) return
  const rows = [...form.value.destinations]
  const { index, destination } = edit.value
  if (index === null) rows.push(destination)
  else rows[index] = destination
  return save(rows)
}
function deleteRow() {
  if (!form.value || removing.value === undefined || saving.value) return
  return save(form.value.destinations.filter((_, index) => index !== removing.value))
}
</script>

<template>
  <v-card title="アプリの通信先">
    <v-card-text class="egress-content">
      <p>選択したアプリの実行環境に、追加で許可する送信先を設定します。</p>
      <v-alert v-if="error" type="error" role="alert">{{ error }}</v-alert>
      <v-alert v-if="message" type="success" role="status">{{ message }}</v-alert>
      <v-alert v-if="catalog && !catalog.environments.length" type="info">設定できる Kubernetes 環境がありません。</v-alert>
      <div v-else-if="catalog" class="egress-fields">
        <v-autocomplete v-model="project" label="テナント ／ アプリ" :items="projects" :disabled="saving" hide-details />
        <v-select v-model="environment" label="実行環境" :items="environments" :disabled="saving" hide-details />
      </div>
      <section v-if="form" aria-label="許可した通信先">
        <div class="egress-toolbar">
          <h3 class="section-title">許可した通信先</h3>
          <v-btn variant="tonal" prepend-icon="mdi-plus" :disabled="!!edit || removing !== undefined"
                 @click="beginEdit(null)">通信先を追加</v-btn>
        </div>
        <v-table>
          <thead><tr><th scope="col">IPv4 アドレス ／ CIDR</th><th scope="col">TCP ポート</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="(row, index) in form.destinations" :key="index">
              <td>{{ row.cidr }}</td><td>{{ row.port }}</td>
              <td><div class="egress-actions">
                <v-btn variant="text" size="small" :disabled="!!edit || removing !== undefined" @click="beginEdit(index)">編集</v-btn>
                <v-btn variant="text" size="small" color="error" :disabled="!!edit || removing !== undefined"
                       @click="removing = index; message = ''; error = ''">削除</v-btn>
              </div></td>
            </tr>
            <tr v-if="!form.destinations.length"><td colspan="3">追加で許可した通信先はありません。</td></tr>
          </tbody>
        </v-table>
      </section>
      <form v-if="edit" class="egress-editor" @submit.prevent="saveEdit">
        <h3 class="section-title">{{ edit.index === null ? '通信先の追加' : '通信先の編集' }}</h3>
        <div class="egress-fields">
          <v-text-field v-model.trim="edit.destination.cidr" required label="IPv4 アドレスまたは CIDR"
                        placeholder="10.20.30.40/32" hide-details :disabled="saving" autofocus />
          <v-text-field v-model.number="edit.destination.port" required label="TCP ポート" type="number"
                        min="1" max="65535" hide-details :disabled="saving" />
        </div>
        <div class="egress-actions">
          <v-btn type="submit" color="primary" :loading="saving">保存</v-btn>
          <v-btn variant="text" :disabled="saving" @click="edit = undefined; error = ''">キャンセル</v-btn>
        </div>
      </form>
      <div v-if="form && removing !== undefined" class="egress-editor">
        <p>{{ form.destinations[removing].cidr }}（TCP {{ form.destinations[removing].port }}）の許可を削除しますか？</p>
        <div class="egress-actions">
          <v-btn color="error" :loading="saving" @click="deleteRow">削除する</v-btn>
          <v-btn variant="text" :disabled="saving" @click="removing = undefined; error = ''">キャンセル</v-btn>
        </div>
      </div>
    </v-card-text>
  </v-card>
</template>

<style scoped>
.egress-content, .egress-editor {
  display: grid;
  gap: var(--sp-6);
}
.egress-fields {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
  gap: var(--sp-5);
}
.egress-editor {
  padding: var(--sp-5);
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 8px;
}
.egress-toolbar, .egress-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--sp-2);
}
.egress-toolbar {
  justify-content: space-between;
  margin-bottom: 12px;
}
@media (max-width: 640px) {
  .egress-fields { grid-template-columns: minmax(0, 1fr); }
}
</style>
