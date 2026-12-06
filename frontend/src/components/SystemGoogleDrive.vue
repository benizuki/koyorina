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
  <div>
    <p class="lead">利用者の指定したGoogleドライブのファイル・フォルダを、生成アプリが読み取れるようにします（読み取り専用）。
      ここで設定するのは、テナントが専用のクライアントを持たないときに使う、共通のクライアントです。
      使えるのは、テナントの管理者が有効にしたテナントのアプリだけです。</p>
    <p class="tip tip--warn my-3">
      <v-icon icon="mdi-alert-outline" />
      <span>スコープの <code>drive.readonly</code> は Google の「制限付き」です。<strong>共通の外部クライアントを複数の組織で
        本番公開するには、Google の審査とセキュリティ評価が要ります。</strong>審査なしで使うには、各組織が自分のGCPプロジェクトの
        「内部」の同意画面のクライアントを作り、テナントの設定に登録してください。</span></p>
    <v-alert v-if="drive.error.value" type="error" density="compact" class="my-3">{{ drive.error.value }}</v-alert>
    <v-progress-linear v-if="drive.loading.value" indeterminate color="primary" class="my-3" />
    <template v-else-if="drive.current.value">
      <p v-if="blocked" class="tip tip--warn my-3">
        <v-icon icon="mdi-alert-outline" />
        <span>シークレットを暗号化する鍵（TENANT_SECRET_KEY）が設定されていないため、保存できません。
          運用担当者に設定を依頼してください。</span></p>

      <h3 class="mt-4">Google側の準備</h3>
      <ol class="steps">
        <li>GCPプロジェクトで Google Drive API と Google Picker API を有効にする。</li>
        <li>OAuth 同意画面を作り、スコープに <code>drive.readonly</code> を追加する。組織内だけで使うなら「内部」。
          外部の利用者がいるなら「外部」で、公開ステータスを「本番」にして審査を受ける
          （「テスト中」のままだと、利用者が100人までで、同意が7日で切れる）。</li>
        <li>OAuth クライアント（ウェブアプリケーション）を作り、承認済みのリダイレクトURIに下の値を登録する。</li>
        <li>ファイル選択ダイアログ用に Google Picker API を有効にし、APIキーを作る。キーは Google Picker API だけに制限する。
          ウェブサイトで制限するときは、この{{ APP_NAME }}のオリジンに加えて <code>https://docs.google.com/*</code> も許可する
          （許可しないとダイアログが「API developer key is invalid」で開かない）。</li>
      </ol>
      <div class="redirect">
        <span class="label">リダイレクトURI</span>
        <code>{{ drive.current.value.redirect_uri }}</code>
        <v-btn icon="mdi-content-copy" variant="text" size="small" aria-label="リダイレクトURIをコピー"
          @click="copy(drive.current.value.redirect_uri)" />
      </div>

      <div class="form">
        <v-text-field v-model="form.client_id" label="OAuth クライアントID"
          placeholder="123456789012-xxxx.apps.googleusercontent.com" persistent-placeholder class="wide" />
        <v-text-field v-model="secret" type="password" autocomplete="off" label="クライアントシークレット"
          :placeholder="drive.current.value.client_secret_configured ? '設定済み（入れ替えるときだけ入力）' : ''"
          :disabled="blocked" persistent-placeholder class="wide" />
        <v-text-field v-model="form.picker_api_key" label="ファイル選択ダイアログ用のAPIキー（Google Picker）"
          hint="入れる場合は、画面に渡る値です。Googleのコンソールで、APIとリファラを制限してください" persistent-hint />
        <v-text-field v-model="form.project_number" label="プロジェクト番号" hint="ファイル選択ダイアログに使います" persistent-hint />
      </div>
      <v-switch v-model="form.enabled" color="primary" hide-details class="mt-3"
        label="Googleドライブ連携を使えるようにする" />
      <p class="meta mt-2">求めるスコープは <code>{{ drive.current.value.scope }}</code>（読み取りだけ）です。
        アプリが読めるのは、利用者が{{ APP_NAME }}の確認画面で許可したファイル・フォルダ（と配下）だけです。</p>
      <p class="meta">組織がサードパーティアプリを制限している場合、その組織の管理者が、
        Google管理コンソールでこのクライアントIDを許可する必要があります。</p>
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
.redirect { display: flex; align-items: center; gap: var(--sp-2); margin: var(--sp-3) 0; padding: var(--sp-2) var(--sp-3);
  background: var(--surface-subtle); border: 1px solid var(--border-default); border-radius: var(--radius-md); }
.redirect .label { color: var(--ink-3); font-size: var(--fs-xs); }
.redirect code { overflow-wrap: anywhere; flex: 1; }
.form { display: grid; grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr)); gap: var(--sp-3);
  margin-top: var(--sp-3); align-items: start; }
.form .wide { grid-column: 1 / -1; }
.meta { color: var(--ink-4); font-size: var(--fs-xs); }
.actions { display: flex; justify-content: flex-end; gap: var(--sp-2); margin-top: var(--sp-4); }
</style>
