import { ref } from 'vue'

const buildName = import.meta.env.VITE_APP_NAME || 'Koyorina'
export const APP_NAME = ref(buildName)

export function setDisplayName(name?: string) {
  APP_NAME.value = name?.trim() || buildName
  document.title = `${APP_NAME.value} — アプリ作成`
}
