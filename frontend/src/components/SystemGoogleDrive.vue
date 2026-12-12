<script setup lang="ts">
import { APP_NAME } from '@/branding'
import { computed, onMounted, ref, watch } from 'vue'
import { useSystemGoogleDrive } from '@/composables/useGoogleDrive'

// 生成アプリがGoogleドライブから選んだファイルを読めるようにする仕組みの、共通のOAuthクライアント。
// 同意・トークンの保管はKoyorina本体が行い、アプリはGoogleのトークンを見ない。
// Googleに登録するのはここの1つだけで、アプリを増やしても登録は増えない。
const drive = useSystemGoogleDrive()
const form = ref({ enabled: false, client_id: '', picker_api_key: '', project_number: '' })
const secret = ref('')

watch(drive.current, value => {
  if (value) form.value = { enabled: value.enabled, client_id: value.client_id,
    picker_api_key: value.picker_api_key, project_number: value.project_number }
})
onMounted(drive.refresh)

const blocked = computed(() => !drive.current.value?.secrets_available)
const secretMissing = computed(() => form.value.enabled && !secret.value.trim()
  && !drive.current.value?.client_secret_configured)
async function save() {
  if (await drive.save(form.value, secret.value.trim())) secret.value = ''
}
async function copy(text: string) { await navigator.clipboard?.writeText(text) }
</script>

<template>
  <div class="drive-settings">
    <p class="lead">テナント専用のクライアントがない場合に使う、共通の接続設定です。</p>
    <v-alert v-if="drive.error.value" type="error" density="compact">{{ drive.error.value }}</v-alert>
    <v-progress-linear v-if="drive.loading.value" indeterminate color="primary" />
    <template v-else-if="drive.current.value">
      <p v-if="blocked" class="tip tip--warn">
        <v-icon icon="mdi-alert-outline" />
        <span>シークレットを暗号化する鍵（TENANT_SECRET_KEY）が設定されていないため、保存できません。
          運用担当者に設定を依頼してください。</span></p>

      <details class="guide">
        <summary>Google 側の準備とアクセス範囲</summary>
        <div class="guide-body">
          <ol class="steps">
            <li>Google Cloud プロジェクトで Google Drive API と Google Picker API を有効にします。</li>
            <li>OAuth 同意画面の対象を「内部」に設定し、スコープに <code>drive.readonly</code> を追加します。</li>
            <li>OAuth クライアントの種類に「ウェブ アプリケーション」を選び、下のリダイレクト URI を登録します。</li>
            <li>ファイル選択用の API キーを作成し、使用できる API を Google Picker API に制限します。
              ウェブサイトの制限には、この{{ APP_NAME }}のオリジンと <code>https://docs.google.com/*</code> を登録します。</li>
          </ol>
          <p>要求するスコープは <code>{{ drive.current.value.scope }}</code>（読み取り専用）です。
            テナント管理者が連携を有効にすると、生成アプリは利用者が確認画面で許可したファイル・フォルダとその配下を読み取れます。</p>
          <p>組織でサードパーティアプリを制限している場合は、Google 管理コンソールでこのクライアント ID を許可してください。</p>
        </div>
      </details>
      <div class="redirect">
        <span class="label">リダイレクトURI</span>
        <code>{{ drive.current.value.redirect_uri }}</code>
        <v-btn icon="mdi-content-copy" variant="text" size="small" aria-label="リダイレクトURIをコピー"
          @click="copy(drive.current.value.redirect_uri)" />
      </div>

      <div class="form">
        <v-text-field v-model="form.client_id" label="OAuth クライアントID"
          placeholder="123456789012-xxxx.apps.googleusercontent.com" persistent-placeholder />
        <v-text-field v-model="secret" type="password" autocomplete="off" label="クライアントシークレット"
          :placeholder="drive.current.value.client_secret_configured ? '設定済み（入れ替えるときだけ入力）' : ''"
          :disabled="blocked" persistent-placeholder />
        <v-text-field v-model="form.picker_api_key" label="Google Picker API キー"
          hint="ブラウザーで使うキーです。API とリファラを制限してください。" persistent-hint />
        <v-text-field v-model="form.project_number" label="プロジェクト番号" hint="ファイル選択ダイアログに使います" persistent-hint />
      </div>
      <v-switch v-model="form.enabled" color="primary" hide-details
        label="Googleドライブ連携を使えるようにする" />
      <div class="actions">
        <v-btn color="primary" :loading="drive.saving.value" :disabled="blocked || secretMissing"
          @click="save">保存する</v-btn>
      </div>
    </template>
  </div>
</template>

<style scoped>
.drive-settings { display: grid; grid-template-columns: minmax(0, 1fr); gap: var(--sp-6);
  max-width: 64rem; margin-top: var(--sp-3); }
.lead, .guide-body { color: var(--ink-3); }
.guide { border: 1px solid var(--border-default); border-radius: var(--radius-md); }
.guide summary { cursor: pointer; padding: var(--sp-3) var(--sp-4); font-weight: var(--fw-medium); }
.guide-body { display: grid; gap: var(--sp-3); padding: 0 var(--sp-4) var(--sp-4);
  font-size: var(--fs-sm); overflow-wrap: anywhere; }
.steps { display: grid; gap: var(--sp-2); padding-left: var(--sp-5); }
.redirect { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center;
  gap: var(--sp-3); padding: var(--sp-3) var(--sp-4); background: var(--surface-subtle);
  border: 1px solid var(--border-default); border-radius: var(--radius-md); }
.redirect .label { color: var(--ink-3); font-size: var(--fs-xs); }
.redirect code { overflow-wrap: anywhere; }
.form { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 22rem), 1fr));
  gap: var(--sp-6); align-items: start; }
.actions { display: flex; justify-content: flex-end; }
@media (max-width: 600px) {
  .redirect { grid-template-columns: minmax(0, 1fr) auto; row-gap: var(--sp-1); }
  .redirect .label { grid-column: 1; }
  .redirect code { grid-column: 1; }
  .redirect .v-btn { grid-column: 2; grid-row: 1 / 3; }
}
</style>
