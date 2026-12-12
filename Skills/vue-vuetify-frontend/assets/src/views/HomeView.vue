<template>
  <v-app-bar flat color="surface">
    <v-app-bar-title>__APP_TITLE__</v-app-bar-title>
    <ThemeToggle />
  </v-app-bar>
  <v-main>
    <v-container class="py-6">
      <!-- 承認済みの業務画面を配置する。 -->
    </v-container>
  </v-main>
</template>

<script setup lang="ts">
import ThemeToggle from '@/components/ThemeToggle.vue'
</script>
