<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useLoginArt, type LoginArtwork } from '@/composables/useLoginArt'

const { refresh, source, versions } = useLoginArt()
const labels: Record<LoginArtwork, string> = { dark: 'ダークテーマの画像', light: 'ライトテーマの画像', wordmark: 'ワードマーク（ブランド名のロゴ）' }
const busy = ref(false), error = ref(''), notice = ref('')
const files = ref<Partial<Record<LoginArtwork, File>>>({})

onMounted(() => refresh().catch(() => { error.value = '画像設定を取得できませんでした。' }))

async function update(theme: LoginArtwork, reset = false) {
  const file = files.value[theme]
  if (!reset && !file) return
  error.value = ''; notice.value = ''; busy.value = true
  try {
    if (!reset && file && file.size > 5 * 1024 * 1024) throw new Error('5 MiB以下のPNG画像を選択してください。')
    const response = await fetch(`/api/system/login-art/${theme}`, reset
      ? { method: 'DELETE', headers: { 'Content-Type': 'application/json' } }
      : { method: 'PUT', headers: { 'Content-Type': 'image/png' }, body: file })
    if (!response.ok) throw new Error((await response.json().catch(() => null))?.error ?? '画像を変更できませんでした。')
    await refresh()
    files.value[theme] = undefined
    notice.value = `${labels[theme]}を${reset ? '初期画像に戻しました' : '変更しました'}。`
  } catch (e) { error.value = e instanceof Error ? e.message : '画像を変更できませんでした。' }
  finally { busy.value = false }
}
</script>

<template>
  <v-alert v-if="error" type="error" class="mb-4">{{ error }}</v-alert>
  <v-alert v-if="notice" type="success" class="mb-4">{{ notice }}</v-alert>
  <v-row>
    <v-col v-for="(title, theme) in labels" :key="theme" cols="12" md="4">
      <v-card :title="title">
        <v-img :src="source(theme)" height="180" :alt="title" />
        <v-card-text>
          <v-file-input v-model="files[theme]" label="ログイン画像（PNG、5 MiBまで）" accept="image/png" />
        </v-card-text>
        <v-card-actions>
          <v-btn :disabled="busy || !versions[theme]" @click="update(theme, true)">初期画像に戻す</v-btn>
          <v-btn color="primary" :disabled="busy || !files[theme]" @click="update(theme)">保存</v-btn>
        </v-card-actions>
      </v-card>
    </v-col>
  </v-row>
</template>
