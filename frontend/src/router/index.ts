import { createRouter, createWebHistory } from 'vue-router'
import type { RouteLocationNormalized, RouteRecordRaw } from 'vue-router'
import { api, setUnauthorizedHandler } from '../api/client'
import { useSession } from '../composables/useSession'
import { focusPageHeading, scrollBehavior } from './scroll'

const formerPaths = [
  ['mecze', 'matches'],
  ['mecze/nowy', 'match-create'],
  ['mecze/:id(\\d+)', 'match-detail'],
  ['mecze/:id(\\d+)/edycja', 'match-edit'],
  ['mecze/:id(\\d+)/opisywanie', 'describe-queue'],
  ['klipy', 'clips'],
  ['klipy/nowy', 'standalone-new'],
  ['klipy/:id(\\d+)', 'clip-detail'],
  ['nagrania/:id(\\d+)', 'recording'],
  ['nagrania/:id(\\d+)/edycja', 'recording-edit'],
  ['powiadomienia', 'notifications'],
  ['powiadomienia/ustawienia', 'notification-settings'],
  ['grupy', 'groups'],
  ['grupy/:id(\\d+)', 'group-detail'],
  ['grupy/:id(\\d+)/do-oceny', 'group-review'],
  ['zestawy', 'sets'],
  ['zestawy/:id(\\d+)', 'set-detail'],
  ['zestawy/:id(\\d+)/klipy/:clipId(\\d+)', 'set-clip'],
  ['administracja/:section(users|categories|sheet-elements|leagues|tags|retention|activity|audit|workspaces)?', 'administration'],
  ['arkusze/:id(\\d+)', 'sheet'],
  ['samooceny', 'self-assessments'],
  ['samooceny/nowa', 'self-assessment-new'],
  ['samooceny/:id(\\d+)', 'self-assessment'],
  ['sedziowie/:id(\\d+)', 'referee'],
] as const

const formerRoutes: RouteRecordRaw[] = [
  ...formerPaths.map(([path, name]) => ({ path, redirect: { name } })),
  {
    path: 'arkusze/:id(\\d+)/edycja',
    redirect: to => ({ name: 'sheet', params: { id: to.params.id, mode: 'edit' } }),
  },
  {
    path: 'samooceny/:id(\\d+)/edycja',
    redirect: to => ({ name: 'self-assessment', params: { id: to.params.id, mode: 'edit' } }),
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/auth/login', name: 'login', component: () => import('../views/LoginView.vue'), meta: { title: 'Logowanie' } },
    { path: '/connection-error', name: 'connection-error', component: () => import('../views/ConnectionErrorView.vue'), meta: { title: 'Brak połączenia' } },
    { path: '/auth/reset', name: 'password-reset', component: () => import('../views/PasswordResetView.vue'), meta: { standalone: true, title: 'Odzyskiwanie hasła' } },
    { path: '/set-password/:token', name: 'set-password', component: () => import('../views/SetPasswordView.vue'), meta: { standalone: true, title: 'Ustaw hasło' } },
    { path: '/join/:token', name: 'join', component: () => import('../views/JoinView.vue'), meta: { standalone: true, title: 'Zaproszenie' } },
    { path: '/register/:token', name: 'register', component: () => import('../views/RegisterView.vue'), meta: { standalone: true, title: 'Załóż konto' } },
    { path: '/s/:code', name: 'public-share', component: () => import('../views/PublicShareView.vue'), meta: { standalone: true, title: 'Udostępnione klipy' } },
    { path: '/unsubscribe/:token', name: 'unsubscribe', component: () => import('../views/UnsubscribeView.vue'), meta: { standalone: true, title: 'Wypisanie z podsumowań' } },
    {
      path: '/', component: () => import('../layouts/MainLayout.vue'), meta: { requiresAuth: true },
      children: [
        { path: '', redirect: { name: 'matches' } },
        { path: 'matches', name: 'matches', component: () => import('../views/MatchesView.vue'), meta: { list: true, title: 'Mecze' } },
        { path: 'matches/:id(\\d+)', name: 'match-detail', component: () => import('../views/MatchDetailView.vue'), meta: { object: 'matches', title: 'Szczegóły meczu' } },
        { path: 'matches/new', name: 'match-create', component: () => import('../views/MatchFormView.vue'), meta: { creates: true, title: 'Nowy mecz' } },
        { path: 'matches/:id(\\d+)/edit', name: 'match-edit', component: () => import('../views/MatchFormView.vue'), meta: { object: 'matches', title: 'Edycja meczu' } },
        { path: 'matches/:id(\\d+)/describe', name: 'describe-queue', component: () => import('../views/DescribeQueueView.vue'), meta: { object: 'matches', title: 'Opisywanie znaczników' } },
        { path: 'clips/:id(\\d+)', name: 'clip-detail', component: () => import('../views/ClipDetailView.vue'), meta: { object: 'clips', title: 'Szczegóły klipu' } },
        { path: 'clips/new', name: 'standalone-new', component: () => import('../views/StandaloneNewView.vue'), meta: { creates: true, title: 'Dodaj klip bez meczu' } },
        { path: 'clips', name: 'clips', component: () => import('../views/ClipsView.vue'), meta: { list: true, title: 'Klipy' } },
        { path: 'recordings/:id(\\d+)', name: 'recording', component: () => import('../views/RecordingView.vue'), meta: { object: 'videos', title: 'Analiza nagrania' } },
        { path: 'recordings/:id(\\d+)/edit', name: 'recording-edit', component: () => import('../views/RecordingEditView.vue'), meta: { object: 'videos', title: 'Edycja nagrania' } },
        { path: 'notifications', name: 'notifications', component: () => import('../views/NotificationsView.vue'), meta: { list: true, title: 'Powiadomienia' } },
        { path: 'notifications/settings', name: 'notification-settings', component: () => import('../views/NotificationSettingsView.vue'), meta: { title: 'Ustawienia powiadomień' } },
        { path: 'groups', name: 'groups', component: () => import('../views/GroupsView.vue'), meta: { list: true, title: 'Grupy szkoleniowe' } },
        { path: 'groups/:id(\\d+)', name: 'group-detail', component: () => import('../views/GroupDetailView.vue'), meta: { object: 'groups', title: 'Grupa szkoleniowa' } },
        { path: 'groups/:id(\\d+)/review', name: 'group-review', component: () => import('../views/GroupReviewView.vue'), meta: { object: 'groups', title: 'Klipy do oceny' } },
        { path: 'training-sets', name: 'sets', component: () => import('../views/SetsView.vue'), meta: { list: true, title: 'Zestawy szkoleniowe' } },
        { path: 'training-sets/:id(\\d+)', name: 'set-detail', component: () => import('../views/SetDetailView.vue'), meta: { object: 'sets', title: 'Zestaw szkoleniowy' } },
        { path: 'training-sets/:id(\\d+)/clips/:clipId(\\d+)', name: 'set-clip', component: () => import('../views/SetClipView.vue'), meta: { object: 'sets', title: 'Klip szkoleniowy' } },
        { path: 'admin/:section(users|categories|sheet-elements|leagues|tags|retention|activity|audit|workspaces)?', name: 'administration', component: () => import('../views/AdminView.vue'), meta: { list: true, title: 'Administracja' } },
        { path: 'sheets/:id(\\d+)/:mode(edit)?', name: 'sheet', component: () => import('../views/SheetView.vue'), meta: { object: 'sheets', title: 'Arkusz oceny' } },
        { path: 'self-assessments/new', name: 'self-assessment-new', component: () => import('../views/SelfAssessmentNewView.vue'), meta: { creates: true, title: 'Nowa samoocena' } },
        { path: 'self-assessments', name: 'self-assessments', component: () => import('../views/SelfAssessmentsView.vue'), meta: { list: true, title: 'Samooceny' } },
        { path: 'self-assessments/:id(\\d+)/:mode(edit)?', name: 'self-assessment', component: () => import('../views/SelfAssessmentView.vue'), meta: { object: 'self-assessments', title: 'Samoocena' } },
        { path: 'referees/:id(\\d+)', name: 'referee', component: () => import('../views/RefereeView.vue'), meta: { list: true, title: 'Profil sędziego' } },
        { path: 'workspaces/:id(\\d+)', name: 'workspace', component: () => import('../views/WorkspaceView.vue'), meta: { list: true, title: 'Organizacja' } },
        ...formerRoutes,
        { path: ':pathMatch(.*)*', name: 'not-found', component: () => import('../views/NotFoundView.vue'), meta: { title: 'Nie znaleziono strony' } },
      ],
    },
  ],
  scrollBehavior,
})

function loginLocation(to: RouteLocationNormalized) {
  const keepRoom = to.name === 'recording' && to.hash.startsWith('#room=')
  return { name: 'login', query: { next: keepRoom ? to.fullPath.split('#')[0] : to.fullPath }, hash: keepRoom ? to.hash : '' }
}

setUnauthorizedHandler(() => {
  const current = router.currentRoute.value
  if (!current.meta.requiresAuth) return
  useSession().clear()
  void router.replace(loginLocation(current))
})

/** A link to something in another of the account's workspaces opens it and selects that workspace. */
async function selectWorkspaceOf(kind: string, id: string) {
  const session = useSession()
  try {
    const { workspace_id } = await api<{ workspace_id: number }>(`/${kind}/${id}/workspace`)
    if (workspace_id !== session.user.value?.workspace?.id) await session.switchWorkspace(workspace_id)
  } catch { /* the page itself says why the object cannot be opened */ }
}

router.beforeEach(async (to, from) => {
  if (to.name === 'connection-error' || to.meta.standalone) return
  const session = useSession()
  try {
    await session.initialize()
  } catch {
    return { name: 'connection-error' }
  }
  if (to.meta.requiresAuth && !session.user.value) {
    return loginLocation(to)
  }
  if (to.name === 'login' && session.user.value) return { name: 'matches' }
  if (to.query.organization !== undefined) {
    // A link from an e-mail names the organization of the event: a shared match shows in several.
    const { organization, ...query } = to.query
    const id = Number(organization)
    if (session.user.value?.workspaces.some(item => item.id === id) && id !== session.user.value.workspace?.id) {
      try { await session.switchWorkspace(id) } catch { /* the page opens in the selected one */ }
    }
    return { path: to.path, query, hash: to.hash, replace: true }
  }
  const opened = to.name !== from.name || to.params.id !== from.params.id || to.params.mode !== from.params.mode
  if (opened && to.meta.object && (session.user.value?.workspaces.length ?? 0) > 1) {
    await selectWorkspaceOf(String(to.meta.object), String(to.params.id))
  }
})

router.afterEach((to, from, failure) => {
  document.title = `${String(to.meta.title || 'Analiza meczu')}, Ref Clips`
  if (!failure && to.path !== from.path) useSession().showCurrent()
  if (!failure && from.matched.length && to.path !== from.path) focusPageHeading()
})

export default router
