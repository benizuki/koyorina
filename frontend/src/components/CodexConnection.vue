<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useCodex } from '@/composables/useCodex'
const props = defineProps<{ tenantId?: string | null }>()
const { status, loading, error, refresh, login, logout } = useCodex(() => props.tenantId)
const disconnect = ref(false), forget = ref(false)
async function confirmDisconnect() { await logout(); disconnect.value = false }
// 共通キーの設定のときは、各自のChatGPTのログイン情報だけを消す（共通キーはそのまま）。
async function confirmForget() { await logout(); forget.value = false }
// 認証コードの期限。テンプレートの v-else-if の絞り込みが式の中まで届かないので、ここで求める。
const loginExpiresAt = computed(() => {
  const expires = status.value?.login?.expires_at
  return expires ? new Date(expires).toLocaleTimeString('ja-JP') : ''
})
onMounted(refresh)
</script>

<template>
  <v-card class="pa-4 mb-4">
    <div class="d-flex flex-wrap align-center ga-3">
      <h2>Codexアカウント</h2>
      <template v-if="status?.status === 'connected'">
        <span v-if="status.auth_type === 'apiKey'" class="chip chip--brand">共通APIキーで利用中</span>
        <template v-else>
          <span class="chip chip--brand">接続済み</span>
          <span class="account-name">{{ status.email || 'ChatGPTアカウント' }}<span v-if="status.plan"> ／ {{ status.plan }}</span></span>
        </template>
      </template>
      <span v-else-if="status?.status === 'pending'">認証待ち</span>
      <span v-else-if="status?.status === 'preparing'">実行環境を準備中…</span>
      <span v-else-if="status?.status === 'unavailable'">実行環境が未設定です。管理者にご連絡ください。</span>
      <span v-else-if="status?.auth_mode === 'shared'">共通APIキーで接続できません。管理者にご連絡ください。</span>
      <span v-else-if="status">コード生成に使うChatGPTアカウントを接続してください。</span>

      <div class="d-flex flex-wrap align-center ga-2 ms-auto">
        <v-btn variant="text" prepend-icon="mdi-refresh" aria-label="接続状態を更新" :disabled="loading" @click="refresh">更新</v-btn>
        <v-btn v-if="status?.status === 'connected' && status.auth_type !== 'apiKey'"
          variant="outlined" color="error" :disabled="loading || status.busy" @click="disconnect = true">接続を解除</v-btn>
        <v-btn v-else-if="status?.status === 'pending' && status.login" variant="text" :loading="loading" @click="logout">認証をキャンセル</v-btn>
        <v-btn v-else-if="status?.status === 'disconnected' && status.auth_mode !== 'shared'"
          color="primary" :loading="loading" @click="login">Codexへログイン</v-btn>
      </div>
    </div>
    <v-alert v-if="error || status?.error" type="error" class="mt-3">{{ error || status?.error }}</v-alert>
    <div v-if="status?.status === 'connected' && status.auth_type === 'apiKey' && status.individual_login"
      class="d-flex flex-wrap align-center ga-3 mt-3">
      <span>個人用のChatGPTログイン情報も保存されています。</span>
      <v-btn variant="outlined" color="error" :disabled="loading || status.busy" @click="forget = true">
        ChatGPTのログイン情報を削除</v-btn>
    </div>
    <template v-else-if="status?.status === 'pending' && status.login">
      <p class="tip tip--warn mt-3">認証コードはChatGPTの認証画面に入力し、他の人には共有しないでください。</p>
      <div class="d-flex flex-wrap align-center ga-3 mt-4">
        <v-text-field :model-value="status.login.user_code" label="認証コード" readonly density="compact" hide-details />
        <span>期限の目安 {{ loginExpiresAt }}</span>
        <v-btn color="primary" href="https://auth.openai.com/codex/device" target="_blank" rel="noopener noreferrer">ChatGPTの認証画面を開く</v-btn>
      </div>
    </template>
    <v-dialog v-model="disconnect" max-width="560"><v-card class="pa-6">
      <h2>Codexの接続を解除しますか？</h2><p class="my-4">次回生成時にChatGPTでの再認証が必要です。作成済みコードは削除しません。</p>
      <v-card-actions><v-btn @click="disconnect = false">キャンセル</v-btn><v-btn color="error" :loading="loading" @click="confirmDisconnect">接続を解除</v-btn></v-card-actions>
    </v-card></v-dialog>
    <v-dialog v-model="forget" max-width="560"><v-card class="pa-6">
      <h2>ChatGPTのログイン情報を削除しますか？</h2><p class="my-4">共通APIキーでの生成はこのまま使えます。各自の認証に戻ったときは、ChatGPTでの再認証が必要です。作成済みコードは削除しません。</p>
      <v-card-actions><v-btn @click="forget = false">キャンセル</v-btn><v-btn color="error" :loading="loading" @click="confirmForget">削除する</v-btn></v-card-actions>
    </v-card></v-dialog>
  </v-card>
</template>

<style scoped>
.account-name { min-width: 0; overflow-wrap: anywhere; }
</style>
