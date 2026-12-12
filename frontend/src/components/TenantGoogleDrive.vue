<script setup lang="ts">
import { APP_NAME } from '@/branding'
import { computed, onMounted, ref, watch } from 'vue'
import { useTenantGoogleDrive } from '@/composables/useGoogleDrive'
import type { Tenant } from '@/types'

// このテナントのアプリでGoogleドライブ連携を使えるか。
// 複数の組織が使うときは、各組織が自分のGCPプロジェクトで「内部」の同意画面のクライアントを作って登録する
// （drive.readonly は制限付きスコープで、共通の外部クライアントは Google の審査が要る。内部なら要らない）。
const props = defineProps<{ tenant: Tenant }>()
const drive = useTenantGoogleDrive(props.tenant.id)
const form = ref({ enabled: false, own_client: false, client_id: '', picker_api_key: '', project_number: '' })
const secret = ref(''), showPicker = ref(false)

watch(drive.current, value => {
  if (!value) return
  form.value = { enabled: value.enabled, own_client: value.own_client, client_id: value.client_id,
    picker_api_key: value.picker_api_key, project_number: value.project_number }
  showPicker.value = true
})
onMounted(drive.refresh)

const blocked = computed(() => form.value.own_client && !drive.current.value?.secrets_available)
const secretMissing = computed(() => form.value.own_client && !secret.value.trim()
  && !(drive.current.value?.client_secret_configured && form.value.client_id === drive.current.value.client_id))
async function save() {
  if (await drive.save(form.value, form.value.own_client ? secret.value.trim() : '')) secret.value = ''
}
async function copy(text: string) { await navigator.clipboard?.writeText(text) }
</script>

<template>
  <div>
    <p class="lead">このテナントで作るアプリが、利用者の指定したGoogleドライブのファイル・フォルダを読めるようにします。
      読み取り専用で、Googleのトークンはアプリには渡らず、{{ APP_NAME }}が仲介します。</p>
    <v-alert v-if="drive.error.value" type="error" density="compact" class="my-3">{{ drive.error.value }}</v-alert>
    <v-progress-linear v-if="drive.loading.value" indeterminate color="primary" class="my-3" />
    <template v-else-if="drive.current.value">
      <v-switch v-model="form.enabled" color="primary" hide-details class="my-2"
        label="このテナントのアプリでGoogleドライブ連携を使えるようにする" />

      <h3 class="section-title mt-4">使うOAuthクライアント</h3>
      <v-radio-group v-model="form.own_client" hide-details class="my-2" aria-label="OAuthクライアント">
        <v-radio :value="false" :disabled="!drive.current.value.system_enabled"
          :label="drive.current.value.system_enabled ? 'システム共通のクライアントを使う'
            : 'システム共通のクライアントを使う（システムで未設定のため選べません）'" />
        <v-radio :value="true" label="このテナント専用のクライアントを使う（組織のGCPプロジェクトで作る）" />
      </v-radio-group>

      <template v-if="form.own_client">
        <ol class="steps">
          <li>組織のGCPプロジェクトで Google Drive API と Google Picker API を有効にする。</li>
          <li>OAuth 同意画面を<strong>「内部」</strong>で作り、スコープに <code>drive.readonly</code> を追加する
            （内部なら、Googleの審査は要らない。組織のアカウントだけが使える）。</li>
          <li>OAuth クライアント（ウェブアプリケーション）を作り、承認済みのリダイレクトURIに下の値を登録する。</li>
        </ol>
        <div class="client">
          <span class="label">リダイレクトURI</span>
          <code>{{ drive.current.value.redirect_uri }}</code>
          <v-btn icon="mdi-content-copy" variant="text" size="small" aria-label="リダイレクトURIをコピー"
            @click="copy(drive.current.value.redirect_uri)" />
        </div>
        <p v-if="blocked" class="tip tip--warn my-3">
          <v-icon icon="mdi-alert-outline" />
          <span>シークレットを暗号化する鍵（TENANT_SECRET_KEY）が設定されていないため、保存できません。
            運用担当者に設定を依頼してください。</span></p>
        <div class="form">
          <v-text-field v-model="form.client_id" label="OAuth クライアントID" class="wide"
            placeholder="123456789012-xxxx.apps.googleusercontent.com" persistent-placeholder />
          <v-text-field v-model="secret" type="password" autocomplete="off" label="クライアントシークレット"
            :placeholder="drive.current.value.client_secret_configured ? '設定済み（入れ替えるときだけ入力）' : ''"
            :disabled="blocked" persistent-placeholder class="wide" />
        </div>
        <v-btn variant="text" :prepend-icon="showPicker ? 'mdi-chevron-up' : 'mdi-chevron-down'" class="mt-1"
          @click="showPicker = !showPicker">ファイル選択ダイアログの設定（Google Picker）</v-btn>
        <div v-if="showPicker" class="form">
          <v-text-field v-model="form.picker_api_key" label="APIキー（Google Picker）"
            :hint="`${APP_NAME}のオリジンと docs.google.com の両方を許可してください`" persistent-hint />
          <v-text-field v-model="form.project_number" label="プロジェクト番号" />
        </div>
      </template>

      <template v-if="drive.current.value.effective_client_id">
        <h3 class="section-title mt-4">組織でサードパーティアプリを制限している場合</h3>
        <p class="meta my-2">Google Workspace の管理者が、管理コンソールの「セキュリティ → APIの制御 → アプリのアクセス制御」で、
          次のクライアントIDを許可してください。許可されていないと、利用者が同意できません。</p>
        <div class="client">
          <code>{{ drive.current.value.effective_client_id }}</code>
          <v-btn icon="mdi-content-copy" variant="text" size="small" aria-label="クライアントIDをコピー"
            @click="copy(drive.current.value.effective_client_id)" />
        </div>
      </template>
      <p class="meta mt-3">求めるスコープは <code>{{ drive.current.value.scope }}</code>（読み取りだけ）です。
        アプリが読めるのは、利用者が{{ APP_NAME }}の確認画面で許可したファイル・フォルダ（と配下）だけです。</p>
      <div class="actions">
        <v-btn color="primary" :loading="drive.saving.value" :disabled="blocked || secretMissing"
          @click="save">保存する</v-btn>
      </div>
    </template>
  </div>
</template>

<style scoped>
.lead { color: var(--ink-3); }
.steps { color: var(--ink-3); font-size: var(--fs-sm); padding-left: var(--sp-5); margin: var(--sp-2) 0; }
.meta { color: var(--ink-4); font-size: var(--fs-xs); }
.client { display: flex; align-items: center; gap: var(--sp-2); padding: var(--sp-2) var(--sp-3);
  background: var(--surface-subtle); border: 1px solid var(--border-default); border-radius: var(--radius-md); }
.client .label { color: var(--ink-3); font-size: var(--fs-xs); }
.client code { overflow-wrap: anywhere; flex: 1; }
.form { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr));
  gap: var(--form-row-gap) var(--form-column-gap); margin-top: var(--sp-6); align-items: start; }
.form .wide { grid-column: 1 / -1; }
.actions { flex-wrap: wrap; display: flex; justify-content: flex-end; gap: var(--sp-2); margin-top: var(--sp-4); }
</style>
