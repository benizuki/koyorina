<script setup lang="ts">
import { ref } from 'vue'
import { api } from '@/composables/useApi'
import { validAppSlug } from '@/appSlug'
import type { Project } from '@/types'
import AppSlugField from './AppSlugField.vue'

const props = defineProps<{ project: Project }>()
const emit = defineEmits<{ saved: [project: Project] }>()
const opened = ref(false), busy = ref(false), slug = ref(''), error = ref('')
type Identity = { app_slug: string | null; image_name: string | null; locked: boolean }
const current = ref<Identity>()
const path = '/api/projects/' + props.project.id + '/app-name'
async function open() {
  opened.value = true
  busy.value = true
  error.value = ''
  current.value = undefined
  try {
    current.value = await api<Identity>(path)
    slug.value = current.value.app_slug ?? ''
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
async function save() {
  if (busy.value || !validAppSlug(slug.value) || !current.value || current.value.locked) return
  busy.value = true
  error.value = ''
  try {
    const result = await api<Pick<Identity, 'app_slug' | 'image_name'>>(path, 'PUT', { slug: slug.value })
    emit('saved', { ...props.project, ...result })
    opened.value = false
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>
<template>
  <v-btn :color="project.app_slug ? undefined : 'warning'" variant="tonal" prepend-icon="mdi-card-text-outline" @click="open">
    {{ project.app_slug ? '基本情報' : '基本情報・識別名を設定' }}
  </v-btn>
  <v-dialog v-model="opened" max-width="560" scrollable :persistent="busy" aria-label="アプリの基本情報">
    <v-card title="アプリの基本情報" :subtitle="project.name" :loading="busy">
      <v-card-text>
        <v-alert v-if="error" type="error" class="mb-3">{{ error }}</v-alert>
        <template v-if="current">
          <p v-if="current.locked">アプリ識別名　<strong>{{ current.app_slug }}</strong><br>PostgreSQLのDB名を予約済みのため変更できません。</p>
          <AppSlugField v-else v-model="slug" :name="project.name" :tenant-id="project.tenant_id" :disabled="busy" />
          <p v-if="current.image_name" class="mt-3">現在のイメージ名　{{ current.image_name }}</p>
          <p v-if="!current.locked && current.app_slug" class="text-caption">変更は次回のビルドから適用されます。既存のイメージ名は変わりません。</p>
        </template>
      </v-card-text>
      <v-card-actions>
        <v-btn :disabled="busy" @click="opened = false">閉じる</v-btn>
        <v-btn v-if="current && !current.locked" color="primary" variant="flat" :loading="busy"
          :disabled="!validAppSlug(slug) || slug.toLowerCase() === current.app_slug" @click="save">識別名を保存</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>
