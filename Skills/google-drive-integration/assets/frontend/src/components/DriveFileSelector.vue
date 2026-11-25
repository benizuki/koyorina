<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useDriveFiles, type DriveItem, type DriveSelection } from '@/composables/useDriveFiles'

// Googleドライブのファイル・フォルダを指定する部品。利用者が共有リンクまたはIDを貼る。
// 指定できるのは、その利用者自身がGoogleで開けるものだけ（Koyorina が確かめる）。
// フォルダを指定したときは、直下を開いて、配下のファイルを選べる。
const emit = defineEmits<{ choose: [payload: { selection: DriveSelection; item?: DriveItem }] }>()
const drive = useDriveFiles()
const reference = ref('')
const opened = ref<Record<string, DriveItem[]>>({})

// ポップアップからの知らせが届かないことがある（Googleの画面を通ると、開いた側との繋がりが切れる場合がある）。
// 画面へ戻ったときに読み直せば、許可された指定は必ず出る。
onMounted(() => { void drive.refresh(); window.addEventListener('focus', drive.refresh) })
onBeforeUnmount(() => window.removeEventListener('focus', drive.refresh))

async function add() {
  const added = await drive.add(reference.value.trim())
  if (added) reference.value = ''
}
async function toggle(selection: DriveSelection) {
  if (opened.value[selection.id]) { delete opened.value[selection.id]; return }
  const listing = await drive.children(selection.id)
  if (listing) opened.value[selection.id] = listing.items
}
</script>

<template>
  <section aria-label="Googleドライブから読み込む">
    <v-alert v-if="drive.error.value" type="error" density="compact" class="mb-3">{{ drive.error.value }}</v-alert>
    <v-form class="entry" @submit.prevent="add">
      <v-text-field v-model="reference" label="Googleドライブの共有リンクまたはID" density="comfortable"
        hint="ファイルやフォルダの共有リンクを貼ります。あなたのGoogleアカウントで開けるものだけが使えます。" persistent-hint />
      <v-btn type="submit" color="primary" :loading="drive.loading.value" :disabled="!reference.trim()">指定する</v-btn>
    </v-form>

    <v-list v-if="drive.selections.value.length" lines="one" class="mt-3">
      <template v-for="selection in drive.selections.value" :key="selection.id">
        <v-list-item :title="selection.name"
          :prepend-icon="selection.is_folder ? 'mdi-folder-outline' : 'mdi-file-outline'">
          <template #append>
            <v-btn v-if="selection.is_folder" variant="text" size="small" @click="toggle(selection)">
              {{ opened[selection.id] ? '閉じる' : '中を見る' }}</v-btn>
            <v-btn v-else variant="tonal" size="small" @click="emit('choose', { selection })">使う</v-btn>
            <v-btn icon="mdi-close" variant="text" size="small" aria-label="指定を取り消す"
              @click="drive.remove(selection.id)" />
          </template>
        </v-list-item>
        <v-list v-if="opened[selection.id]" density="compact" class="children">
          <v-list-item v-for="item in opened[selection.id]" :key="item.ref" :title="item.name"
            :prepend-icon="item.is_folder ? 'mdi-folder-outline' : 'mdi-file-outline'">
            <template v-if="!item.is_folder" #append>
              <v-btn variant="tonal" size="small" @click="emit('choose', { selection, item })">使う</v-btn>
            </template>
          </v-list-item>
          <v-list-item v-if="!opened[selection.id].length" title="この中にファイルはありません。" />
        </v-list>
      </template>
    </v-list>
    <p v-else class="empty">まだ指定されていません。</p>
  </section>
</template>

<style scoped>
.entry { display: flex; gap: var(--sp-3); align-items: flex-start; }
.children { margin-left: var(--sp-6); }
.empty { margin-top: var(--sp-3); color: var(--ink-3); }
</style>
