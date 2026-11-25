<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useDriveFiles, type DriveItem, type DriveSelection } from '@/composables/useDriveFiles'

// Googleドライブのファイルを、ファイル選択ダイアログで選ぶ部品。手元のファイルを選ぶのと同じ感覚で使う。
// 押す → ダイアログで選ぶ → choose が届く。フォルダを選んだときは、その中のファイルを続けて選ぶ。
defineProps<{ label?: string }>()
const emit = defineEmits<{ choose: [payload: { selection: DriveSelection; item?: DriveItem }] }>()
const drive = useDriveFiles()
const folder = ref<DriveSelection>(), items = ref<DriveItem[]>([]), trail = ref<DriveItem[]>([]), next = ref('')
const current = computed<DriveItem | undefined>(() => trail.value[trail.value.length - 1])

// ダイアログからの知らせが届かないことがある（Googleの画面を通ると、開いた側との繋がりが切れる場合がある）。
// 画面へ戻ったときに読み直せば、選ばれたものは必ず一覧に入る。
onMounted(() => { void drive.refresh(); window.addEventListener('focus', drive.refresh) })
onBeforeUnmount(() => window.removeEventListener('focus', drive.refresh))

async function pick() {
  const picked = await drive.pick()
  for (const selection of picked.filter(entry => !entry.is_folder)) emit('choose', { selection })
  const opened = picked.find(entry => entry.is_folder)
  if (opened) { folder.value = opened; trail.value = []; await load() }
}
async function load(more = false) {
  if (!folder.value) return
  const listing = await drive.children(folder.value.id, current.value?.ref ?? '', more ? next.value : '')
  if (!listing) return
  items.value = more ? [...items.value, ...listing.items] : listing.items
  next.value = listing.next_page_token ?? ''
}
async function open(item: DriveItem) {
  if (item.is_folder) { trail.value.push(item); await load(); return }
  if (folder.value) emit('choose', { selection: folder.value, item })
}
async function back() { trail.value.pop(); await load() }
</script>

<template>
  <section aria-label="Googleドライブから選ぶ">
    <v-btn color="primary" prepend-icon="mdi-google-drive" :loading="drive.loading.value" @click="pick">
      {{ label ?? 'Googleドライブから選ぶ' }}</v-btn>
    <v-alert v-if="drive.error.value" type="error" density="compact" class="mt-3">
      {{ drive.error.value }}
      <template v-if="drive.needsConsent.value" #append>
        <v-btn variant="text" size="small" @click="drive.connect">接続し直す</v-btn>
      </template>
    </v-alert>

    <v-card v-if="folder" border flat class="mt-3">
      <v-card-title class="folder">
        <v-btn v-if="trail.length" icon="mdi-arrow-left" variant="text" size="small" aria-label="上のフォルダへ"
          @click="back" />
        <span>{{ current?.name ?? folder.name }}</span>
        <v-btn icon="mdi-close" variant="text" size="small" class="ml-auto" aria-label="閉じる"
          @click="folder = undefined" />
      </v-card-title>
      <v-list density="compact">
        <v-list-item v-for="item in items" :key="item.ref" :title="item.name"
          :prepend-icon="item.is_folder ? 'mdi-folder-outline' : 'mdi-file-outline'" @click="open(item)" />
        <v-list-item v-if="!items.length" title="この中にファイルはありません。" />
      </v-list>
      <v-btn v-if="next" variant="text" block @click="load(true)">続きを表示</v-btn>
    </v-card>
  </section>
</template>

<style scoped>
.folder { display: flex; align-items: center; gap: var(--sp-2); font-size: var(--fs-md); }
</style>
