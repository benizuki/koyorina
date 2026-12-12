<script setup lang="ts">
import { fileSourceLabels } from '@/profileLabels'
import type { CreationProfile } from '@/types'

const source = defineModel<CreationProfile['file_source']>()
</script>

<template>
  <section class="source-picker">
    <h2>ファイルをどう取得しますか？</h2>
    <v-radio-group :model-value="source ?? 'manual'" inline hide-details aria-label="ファイルの取得方法"
      @update:model-value="source = $event ?? 'manual'">
      <v-radio v-for="(label, key) in fileSourceLabels" :key="key" :label="label" :value="key" />
    </v-radio-group>
    <p v-if="source === 'google_drive'">
      初回に利用者が許可したファイルを、画面を開いた時と更新時に取得します。テナントのGoogleドライブ連携が必要です。
    </p>
    <p v-else-if="source === 'smb'">
      画面を開いた時と更新時に、共有フォルダの指定ファイルを取得します。接続先・認証情報は生成後に環境変数で設定し、管理者が通信を許可してください。
    </p>
    <p v-else>利用者が端末からファイルを選びます。</p>
  </section>
</template>

<style scoped>
.source-picker { display: grid; gap: var(--sp-2); }
.source-picker :deep(.v-selection-control-group) { flex-wrap: wrap; gap: var(--sp-2) var(--sp-4); }
.source-picker p { color: var(--ink-3); font-size: var(--fs-sm); }
</style>
