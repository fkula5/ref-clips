<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import AppHeader from '../components/layout/AppHeader.vue'
import AppMobileNavigation from '../components/layout/AppMobileNavigation.vue'
import AppSidebar from '../components/layout/AppSidebar.vue'
import { useSession, WORKSPACE_KEY } from '../composables/useSession'
import { errorMessage } from '../api/client'

const route = useRoute()
const router = useRouter()
const $q = useQuasar()
const session = useSession()
const loggingOut = ref(false)
const error = ref('')
const { user, viewEpoch } = session
const noWorkspace = computed(() => user.value !== null && !user.value.workspaces.length)
const awaiting = computed(() => (user.value?.pending_workspaces ?? []).map(name => `„${name}”`).join(', '))
const switching = ref(false)
const changedElsewhere = ref(false)
// Pages that show one workspace's collections and can stay open while the selection changes.
const STAY_ON = ['matches', 'clips', 'groups', 'sets', 'self-assessments', 'notifications', 'notification-settings', 'administration']

async function chooseWorkspace(id: number) {
  if (switching.value || id === user.value?.workspace?.id) return
  switching.value = true
  error.value = ''
  try {
    const from = String(route.name)
    const target = STAY_ON.includes(from) ? { name: from, params: route.params } : { name: 'matches' }
    // Leaving first lets an unsaved form refuse, and drops filters that name the previous workspace's objects.
    if (router.resolve(target).fullPath !== route.fullPath && await router.push(target)) return
    await session.switchWorkspace(id)
    session.rebuildViews()
    if (from === 'workspace' && user.value?.can_see_members) await router.push({ name: 'workspace', params: { id } })
  } catch (err) { error.value = errorMessage(err) }
  finally { switching.value = false }
}

async function recheck() {
  error.value = ''
  try {
    await session.refresh()
  } catch (err) { error.value = errorMessage(err) }
}

async function onStorage(event: StorageEvent) {
  if (event.key !== WORKSPACE_KEY) return
  const before = user.value?.workspace?.id
  try {
    await session.refresh()
  } catch {
    return  // the next request reports it
  }
  if (user.value?.workspace?.id === before) return
  if (route.meta.list) session.rebuildViews()
  else if (route.meta.creates || route.meta.object) changedElsewhere.value = !session.showsCurrent()
}

function reload() {
  location.reload()
}

watch(() => route.path, () => { changedElsewhere.value = false })
onMounted(() => window.addEventListener('storage', onStorage))
onUnmounted(() => window.removeEventListener('storage', onStorage))

function skipToContent() {
  const target = document.getElementById('main-content')
  target?.focus()
  target?.scrollIntoView()
}

async function logout() {
  loggingOut.value = true
  error.value = ''
  try {
    await session.logout()
    await router.replace({ name: 'login' })
  } catch (err) { error.value = errorMessage(err) }
  finally { loggingOut.value = false }
}
</script>

<template>
  <q-layout view="lHh Lpr lFf" class="workspace">
    <a class="skip-link" href="#main-content" @click.prevent="skipToContent">Przejdź do treści</a>
    <AppHeader>
      <template #mobile-navigation>
        <AppMobileNavigation v-if="$q.screen.lt.md" :logging-out="loggingOut" @logout="logout" @choose="chooseWorkspace" />
      </template>
    </AppHeader>
    <AppSidebar v-if="!$q.screen.lt.md" :logging-out="loggingOut" @logout="logout" @choose="chooseWorkspace" />
    <q-page-container>
      <q-banner v-if="error" class="error-banner q-ma-md" role="alert">{{ error }}</q-banner>
      <!-- Not <main>: each page's q-page already renders the main landmark. -->
      <div id="main-content" tabindex="-1">
        <q-banner v-if="changedElsewhere" class="notice-warning q-ma-md" role="alert">
          Wybrana organizacja zmieniła się w innej karcie na „{{ user?.workspace?.name }}”. Ta strona dotyczy poprzedniej.
          <template #action><q-btn flat label="Odśwież stronę" @click="reload" /></template>
        </q-banner>
        <p v-if="$q.screen.lt.md && (user?.workspaces.length ?? 0) > 1" class="current-workspace muted">
          Organizacja: <strong>{{ user?.workspace?.name }}</strong>
        </p>
        <q-banner v-if="user?.workspace?.archived" class="notice-warning q-ma-md" role="status">
          Organizacja „{{ user.workspace.name }}” jest zarchiwizowana. Można ją przeglądać, odtwarzać i pobierać z niej pliki, ale niczego nie można w niej zmienić.
        </q-banner>
        <p v-if="awaiting && !noWorkspace && route.name === 'matches'" class="current-workspace muted" role="status">
          Czekasz na zatwierdzenie prośby o dołączenie: {{ awaiting }}.
        </p>
        <q-page v-if="noWorkspace" class="matches-page">
          <header class="page-heading"><h1>{{ awaiting ? 'Czekasz na zatwierdzenie' : 'Brak organizacji' }}</h1></header>
          <p v-if="awaiting">Prośba o dołączenie do organizacji {{ awaiting }} czeka, aż zatwierdzi ją koordynator albo szkoleniowiec. Do tego czasu nie ma tu nic do pokazania.</p>
          <p v-else>Nie należysz do żadnej organizacji, więc nie ma tu jeszcze nic do pokazania. Poproś administratora o dodanie Cię do organizacji.</p>
          <q-btn color="primary" unelevated no-caps label="Sprawdź ponownie" @click="recheck" />
        </q-page>
        <RouterView v-else v-slot="{ Component }">
          <component :is="Component" :key="viewEpoch" />
        </RouterView>
      </div>
    </q-page-container>
  </q-layout>
</template>

<style scoped>
.current-workspace { margin: 0; padding: 8px 16px 0; font-size: 0.85rem; overflow-wrap: anywhere; }
</style>
