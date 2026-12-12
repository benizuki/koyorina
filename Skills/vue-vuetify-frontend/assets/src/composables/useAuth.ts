import { ref, readonly } from 'vue'
import type { User, Role, Permissions, MeResponse } from '@/types'

// モジュールスコープに置くことで、useAuth() をどこから何度呼んでも
// 同じ状態を指す。ログイン情報は画面ごとに別々だと困るため。
const user = ref<User | null>(null)
const role = ref<Role>('general')
const permissions = ref<Permissions>({
  can_view:         false,
  can_edit:         false,
  can_manage_users: false,
})
const loaded = ref(false)
const error = ref('')

export function useAuth() {
  async function fetchMe(): Promise<void> {
    loaded.value = false
    error.value = ''
    try {
      const res = await fetch(`${import.meta.env.BASE_URL}api/me`)
      if (!res.ok) throw new Error()
      const data = await res.json() as MeResponse
      user.value = data.user
      role.value = data.role
      permissions.value = data.permissions
    } catch {
      user.value = null
      role.value = 'general'
      permissions.value = { can_view: false, can_edit: false, can_manage_users: false }
      error.value = '利用者を確認できません。Koyorinaから開き直してください。'
    } finally {
      loaded.value = true
    }
  }

  // readonly で返し、書き換えは必ずこの composable を経由させる。
  return {
    user:        readonly(user),
    role:        readonly(role),
    permissions: readonly(permissions),
    loaded:      readonly(loaded),
    error:       readonly(error),
    fetchMe,
  }
}
