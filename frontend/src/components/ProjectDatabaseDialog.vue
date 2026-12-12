<script setup lang="ts">
import ProjectDatabase from './ProjectDatabase.vue'

defineProps<{ projectId: string; environment: 'preview' | 'published'; disabled?: boolean }>()
</script>

<template>
  <v-dialog max-width="560" scrollable :aria-label="environment === 'preview' ? 'プレビューのデータベース' : '公開データベース'">
    <template #activator="{ props: activator }">
      <v-btn v-bind="activator" variant="outlined" :disabled="disabled">データベース</v-btn>
    </template>
    <template #default="{ isActive }">
      <ProjectDatabase :project-id="projectId" :environment="environment">
        <template #actions>
          <v-spacer />
          <v-btn @click="isActive.value = false">閉じる</v-btn>
        </template>
      </ProjectDatabase>
    </template>
  </v-dialog>
</template>
