<template>
  <v-app>
    <router-view />
  </v-app>
</template>

<script setup lang="ts">
import { watch } from 'vue'
import { useTheme } from 'vuetify'
import { useThemeMode } from '@/composables/useThemeMode'

// tokens.css（CSS 変数）と Vuetify のテーマを合わせる。
// 片方だけ切り替わると、v-card は明るいのに周りは暗い、という画面になる。
// data-theme 属性は useThemeMode が付け外しするので、ここでは Vuetify 側だけ追随させる。
const theme = useTheme()
const { effectiveTheme, palette } = useThemeMode()
watch([effectiveTheme, palette], ([mode, hue]) => {
  theme.global.name.value = hue === 'green' ? mode : `${hue}-${mode}`
}, { immediate: true })
</script>
