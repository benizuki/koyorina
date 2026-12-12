<script setup lang="ts">
const slug = defineModel<string>({ required: true })
</script>

<template>
  <v-text-field v-model.trim="slug" label="アプリ識別名" placeholder="quality-management"
    required maxlength="32" pattern="[a-zA-Z0-9]+(-[a-zA-Z0-9]+)*" autocomplete="off"
    hint="半角英数字とハイフンで32文字以内。英字は小文字で保存します。"
    persistent-hint :rules="[v => !v || /^[a-zA-Z0-9]+(-[a-zA-Z0-9]+)*$/.test(v) || '半角英数字をハイフンで区切ってください。']" />
</template>
