import { ref } from 'vue'
import dark from '@/assets/brand-login-art.png'
import light from '@/assets/brand-login-art-light.png'
import wordmark from '@/assets/brand-wordmark.png'
import { api } from './useApi'

const defaults = { dark, light, wordmark }
export type LoginArtwork = keyof typeof defaults
const versions = ref<Partial<Record<LoginArtwork, string>>>({})
export function useLoginArt() {
  async function refresh() {
    versions.value = await api('/api/system/login-art')
  }
  function source(theme: LoginArtwork) {
    const version = versions.value[theme]
    return version ? `/api/system/login-art/${theme}?v=${encodeURIComponent(version)}` : defaults[theme]
  }
  return { refresh, source, versions }
}
