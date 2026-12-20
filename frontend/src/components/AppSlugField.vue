<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { api } from '@/composables/useApi'
import { validAppSlug } from '@/appSlug'

const props = defineProps<{ name?: string; tenantId?: string | null; disabled?: boolean; auto?: boolean }>()
const slug = defineModel<string>({ required: true })
const normalized = computed(() => slug.value.toLowerCase())
const busy = ref(false), message = ref('')
let sequence = 0
watch(() => [props.name, props.tenantId, slug.value], () => {
  sequence++
  busy.value = false
  message.value = ''
}, { flush: 'sync' })
onUnmounted(() => { sequence++ })
async function suggest(automatic = false) {
  const name = props.name?.trim()
  if (!name || busy.value || props.disabled || (automatic && slug.value)) return
  const id = ++sequence
  const tenant = props.tenantId ? '?tenant_id=' + encodeURIComponent(props.tenantId) : ''
  busy.value = true
  message.value = ''
  try {
    const result = await api<{ app_slug: string }>('/api/projects/purpose-draft' + tenant, 'POST', { kind: 'app_slug', name })
    if (id !== sequence) return
    if (!validAppSlug(result.app_slug)) throw new Error()
    slug.value = result.app_slug
  } catch {
    if (id === sequence) message.value = 'AIの候補を取得できませんでした。手入力できます。'
  } finally {
    if (id === sequence) busy.value = false
  }
}
defineExpose({ suggest })
</script>

<template>
  <div class="slug-field">
    <div class="d-flex flex-wrap ga-2 align-start">
      <v-text-field v-model.trim="slug" label="アプリ識別名（必須）" placeholder="equipment-loans"
        required maxlength="32" autocomplete="off" :disabled="disabled" :loading="busy"
        hint="半角英数字とハイフンで32文字以内。英字は小文字で保存します。" persistent-hint
        :rules="[v => !!v || '識別名を入力してください。', v => validAppSlug(v) || '半角英数字をハイフンで区切ってください。']" />
      <v-btn v-if="name !== undefined" variant="tonal" prepend-icon="mdi-auto-fix" :disabled="disabled || !name?.trim()"
        :loading="busy" @click="suggest()">AIで提案</v-btn>
    </div>
    <p v-if="auto" class="mt-2 text-caption">識別名が空の場合、名前の入力後にアプリ名だけをAIに送り、候補を作ります。</p>
    <p v-if="message" role="status" class="mt-2 text-warning">{{ message }}</p>
    <div v-if="validAppSlug(slug)" class="mt-2 text-caption">
      <p>開発DB　<code>{{ normalized }}_dev_xxxxxx</code></p>
      <p>本番DB　<code>{{ normalized }}_prod_xxxxxx</code></p>
      <p>イメージ　<code>{{ normalized }}-xxxxxx</code></p>
      <p>末尾6文字はそれぞれ自動採番されます。PostgreSQLのDB名を予約すると識別名は変更できません。</p>
    </div>
  </div>
</template>
<style scoped>
.slug-field { min-width: 0; overflow-wrap: anywhere; }
.slug-field :deep(.v-input) { flex: 1 1 15rem; }
</style>
