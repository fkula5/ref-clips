import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useSession } from '../../composables/useSession'

export const primaryLinks = [
  { name: 'matches', label: 'Mecze', icon: 'sports_basketball', children: ['match-detail', 'match-create', 'match-edit', 'recording', 'recording-edit', 'describe-queue', 'sheet'] },
  { name: 'clips', label: 'Klipy', icon: 'movie', children: ['clip-detail', 'standalone-new'] },
  { name: 'groups', label: 'Grupy szkoleniowe', icon: 'groups', children: ['group-detail', 'group-review'] },
  { name: 'sets', label: 'Zestawy szkoleniowe', icon: 'video_library', children: ['set-detail', 'set-clip'] },
]

export function useNavigation() {
  const route = useRoute()
  const { user } = useSession()
  function isActive(name: string, children: string[] = []) {
    if (name === 'referee') return route.name === name && route.params.id === String(user.value?.id)
    if (name === 'workspace') return route.name === name && route.params.id === String(user.value?.workspace?.id)
    return route.name === name || (typeof route.name === 'string' && children.includes(route.name))
  }

  // An account without a workspace gets a notice instead of the app.
  const inWorkspace = computed(() => Boolean(user.value?.workspaces.length))
  const mainLinks = computed(() => inWorkspace.value ? primaryLinks : [])

  const accountLinks = computed(() => !inWorkspace.value ? [] : [
    { name: 'standalone-new', label: 'Klip bez meczu', icon: 'add_circle_outline', visible: user.value?.can_add_standalone_clip },
    { name: 'workspace', label: 'Organizacja', icon: 'apartment', params: { id: user.value?.workspace?.id }, visible: user.value?.can_see_members },
    { name: 'administration', label: 'Administracja', icon: 'admin_panel_settings', visible: user.value?.can_access_admin },
    { name: 'self-assessments', label: 'Samooceny', icon: 'assignment', children: ['self-assessment', 'self-assessment-new'], visible: user.value?.can_see_self_assessments },
    { name: 'referee', label: 'Mój profil', icon: 'person', params: { id: user.value?.id }, visible: user.value?.roles.includes('referee') },
  ].filter(link => link.visible))

  return { mainLinks, accountLinks, isActive }
}
