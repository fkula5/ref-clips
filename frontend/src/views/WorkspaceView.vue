<script setup lang="ts">
import HistoryNotice from '../components/common/HistoryNotice.vue'
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import ConfirmAction from '../components/common/ConfirmAction.vue'
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import MetaRow from '../components/common/MetaRow.vue'
import InviteLinks from '../components/workspaces/InviteLinks.vue'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'
import type { SelectOption } from '../types/api'

interface Member {
  id: number; name: string; email: string | null; active: boolean
  coordinator: boolean; coach: boolean; referee: boolean
  can_change_coach: boolean; can_change_referee: boolean; can_remove: boolean
}
interface Page {
  id: number; name: string; coordinator: { id: number; name: string } | null; items: Member[]
  archived: string | null; can_archive: boolean
  pending_work: { videos: number; clips: number; uploads: number } | null
  accounts: { coordinator: SelectOption[]; add: SelectOption[] } | null
  requests: Applicant[]
  invites: { id: number; created: string; expires: string; creator: string | null }[]
  invite_days: number
  shares_history?: boolean
}
interface Applicant { id: number; name: string; email: string; active: boolean; date: string }
type Pending = { kind: 'remove' | 'coach'; member: Member } | { kind: 'reject'; member: Applicant }

const route = useRoute()
const session = useSession()
const { data, error, loading, saving, refresh, save } = useResource<Page>(() => `/workspaces/${route.params.id}`)
const coordinator = ref<string | null>(null)
const added = ref<string | null>(null)
const notice = ref('')
const pending = ref<Pending>()
const confirmation = ref(false)
const stateChange = ref(false)

const archiveMessage = computed(() => {
  const work = data.value?.pending_work
  const waiting = work ? [
    work.videos && `nagrania w konwersji: ${work.videos}`,
    work.clips && `klipy do wycięcia: ${work.clips}`,
    work.uploads && `niedokończone wgrywania: ${work.uploads}`,
  ].filter(Boolean).join(', ') : ''
  return 'Wszyscy, także administratorzy, będą mogli ją tylko przeglądać i pobierać z niej pliki. Nic nie zostanie usunięte, a publiczne linki będą działać, dopóki ktoś ich nie unieważni.'
    + (waiting ? ` Do przywrócenia poczekają: ${waiting}.` : '')
})

async function archiveOrRestore() {
  await change(data.value?.archived ? '/restore' : '/archive')
  stateChange.value = false
}

watch(data, page => { coordinator.value = page?.coordinator ? String(page.coordinator.id) : null })

async function change(path: string, fields: Record<string, string> = {}) {
  notice.value = ''
  const result = await save<{ notice: string }>(`/workspaces/${route.params.id}${path}`, fields)
  confirmation.value = false
  if (!result) return false
  notice.value = result.notice
  // The change may be about the signed-in account: its menu and roles follow.
  await session.refresh()
  refresh()
  return true
}

async function add() {
  if (added.value && await change('/members', { user_id: added.value })) added.value = null
}

function ask(kind: 'remove' | 'coach', member: Member) {
  pending.value = { kind, member }
  confirmation.value = true
}

function askReject(member: Applicant) {
  pending.value = { kind: 'reject', member }
  confirmation.value = true
}

function confirm() {
  if (!pending.value) return
  const { kind, member } = pending.value
  if (kind === 'reject') void change(`/requests/${member.id}/reject`)
  else void (kind === 'remove' ? change(`/members/${member.id}/remove`) : change(`/members/${member.id}/coach`, { active: '0' }))
}

const dialogs = {
  remove: { title: 'Usunąć z organizacji?', label: 'Usuń', message: (name: string) => `${name} straci dostęp do tej organizacji i zniknie z jej grup szkoleniowych. Publiczne linki tej osoby do klipów i nagrań tej organizacji przestaną działać. Linki z zaproszeniem, które utworzyła ta osoba, też przestaną działać, chyba że jest administratorem. Niedokończone wgrywania zostaną przerwane. Mecze, klipy, oceny i arkusze zostaną.` },
  coach: { title: 'Odebrać rolę szkoleniowca?', label: 'Odbierz', message: (name: string) => `${name} straci uprawnienia szkoleniowca w tej organizacji, także do prowadzenia grup. Linki z zaproszeniem, które utworzyła ta osoba, przestaną działać, chyba że jest administratorem.` },
  reject: { title: 'Odrzucić prośbę?', label: 'Odrzuć', message: (name: string) => `${name} nie dołączy do tej organizacji. Konto zostaje.` },
}

function labels(member: Member) {
  return [member.coordinator && 'Koordynator', member.coach && !member.coordinator && 'Szkoleniowiec',
    member.referee && 'Sędzia', !member.active && 'Konto nieaktywne']
}
</script>

<template>
  <q-page class="matches-page document-page">
    <header class="page-heading">
      <div>
        <h1>{{ data?.name ?? 'Organizacja' }}</h1>
        <p v-if="data" class="muted">{{ data.coordinator ? `Koordynator: ${data.coordinator.name}` : 'Brak koordynatora' }}</p>
      </div>
    </header>
    <LoadingSkeleton v-if="loading && !data" variant="list" label="Ładowanie organizacji" />
    <q-banner v-if="error" v-reveal="error" class="error-banner q-my-md" role="alert">{{ error }}</q-banner>
    <q-banner v-if="notice" v-reveal="notice" class="notice-success q-my-md" role="status">{{ notice }}</q-banner>
    <template v-if="data">
      <q-banner v-if="data.archived" class="notice-warning q-mb-lg">
        Zarchiwizowana {{ data.archived }}. Można tylko usuwać osoby, odrzucać prośby i unieważniać linki.
        <template v-if="data.can_archive" #action>
          <q-btn flat no-caps label="Przywróć organizację" :disable="saving" @click="stateChange = true" />
        </template>
      </q-banner>
      <HistoryNotice v-if="data.shares_history && !data.archived && (data.accounts || data.requests.length)" audience="approving" />
      <q-card v-if="data.accounts" flat bordered class="q-mb-lg">
        <q-card-section>
          <h2 class="text-h6">Koordynator</h2>
          <q-form class="q-gutter-sm" @submit="change('/coordinator', { user_id: coordinator ?? '' })">
            <q-select v-model="coordinator" :options="data.accounts.coordinator" outlined emit-value map-options label="Konto koordynatora" />
            <q-btn type="submit" color="primary" unelevated label="Zapisz koordynatora" :loading="saving" :disable="!coordinator" />
          </q-form>
        </q-card-section>
        <q-separator />
        <q-card-section>
          <h2 class="text-h6">Dodaj istniejące konto</h2>
          <p v-if="!data.accounts.add.length" class="muted q-mb-none">Wszystkie aktywne konta należą już do tej organizacji.</p>
          <q-form v-else class="q-gutter-sm" @submit="add">
            <q-select v-model="added" :options="data.accounts.add" outlined emit-value map-options label="Konto do dodania" />
            <q-btn type="submit" color="primary" unelevated label="Dodaj do organizacji" :loading="saving" :disable="!added" />
          </q-form>
        </q-card-section>
      </q-card>
      <section v-if="data.requests.length" aria-label="Prośby o dołączenie" class="q-mb-lg">
        <h2 class="text-h6">Prośby o dołączenie ({{ data.requests.length }})</h2>
        <p v-if="data.archived" class="muted">Zarchiwizowana organizacja nie przyjmuje nowych osób, więc próśb nie można zatwierdzić.</p>
        <p v-else class="muted">Imię i nazwisko wpisuje sama osoba, więc przed zatwierdzeniem sprawdź adres e-mail.</p>
        <q-list bordered separator class="surface-panel rounded-borders">
          <q-item v-for="applicant in data.requests" :key="applicant.id">
            <q-item-section>
              <q-item-label class="text-weight-medium">{{ applicant.name }}</q-item-label>
              <q-item-label caption><MetaRow :items="[applicant.email, applicant.date, !applicant.active && 'Konto nieaktywne']" /></q-item-label>
              <div class="row q-gutter-xs q-mt-sm">
                <q-btn v-if="applicant.active && !data.archived" flat dense no-caps color="primary" label="Zatwierdź" :disable="saving" @click="change(`/requests/${applicant.id}/approve`)" />
                <q-btn flat dense no-caps color="negative" label="Odrzuć" :disable="saving" @click="askReject(applicant)" />
              </div>
            </q-item-section>
          </q-item>
        </q-list>
      </section>
      <InviteLinks :key="data.id" :workspace-id="data.id" :links="data.invites" :days="data.invite_days" :can-create="!data.archived" @saved="refresh" />
      <h2 class="text-h6">Osoby ({{ data.items.length }})</h2>
      <p v-if="!data.items.length" class="muted">W tej organizacji nie ma jeszcze nikogo.</p>
      <q-list v-else bordered separator class="surface-panel rounded-borders">
        <q-item v-for="member in data.items" :key="member.id">
          <q-item-section>
            <q-item-label class="text-weight-medium">{{ member.name }}</q-item-label>
            <q-item-label caption><MetaRow :items="[member.email, ...labels(member)]" /></q-item-label>
            <div v-if="member.can_change_coach || member.can_change_referee || member.can_remove" class="row q-gutter-xs q-mt-sm">
              <template v-if="member.can_change_coach">
                <q-btn v-if="member.coach" flat dense no-caps label="Odbierz rolę szkoleniowca" :disable="saving" @click="ask('coach', member)" />
                <q-btn v-else flat dense no-caps color="primary" label="Mianuj szkoleniowcem" :disable="saving" @click="change(`/members/${member.id}/coach`, { active: '1' })" />
              </template>
              <q-btn v-if="member.can_change_referee" flat dense no-caps :label="member.referee ? 'Odbierz rolę sędziego' : 'Nadaj rolę sędziego'" :disable="saving" @click="change(`/members/${member.id}/referee`, { active: member.referee ? '0' : '1' })" />
              <q-btn v-if="member.can_remove" flat dense no-caps color="negative" label="Usuń z organizacji" :disable="saving" @click="ask('remove', member)" />
            </div>
          </q-item-section>
        </q-item>
      </q-list>
      <section v-if="data.can_archive && !data.archived" class="q-mt-xl" aria-label="Archiwizacja">
        <h2 class="text-h6">Archiwizacja</h2>
        <p class="muted">Zarchiwizowaną organizację można tylko przeglądać. Administrator może ją później przywrócić.</p>
        <q-btn outline no-caps color="negative" label="Zarchiwizuj organizację" :disable="saving" @click="stateChange = true" />
      </section>
      <ConfirmAction
        v-model="stateChange" :busy="saving"
        :title="data.archived ? 'Przywrócić organizację?' : 'Zarchiwizować organizację?'"
        :message="data.archived ? 'Znowu będzie można w niej pracować, a wstrzymane zadania ruszą.' : archiveMessage"
        :label="data.archived ? 'Przywróć' : 'Zarchiwizuj'" :color="data.archived ? 'primary' : 'negative'"
        @confirm="archiveOrRestore"
      />
    </template>
    <ConfirmAction
      v-if="pending" v-model="confirmation" :busy="saving"
      :title="dialogs[pending.kind].title" :message="dialogs[pending.kind].message(pending.member.name)"
      :label="dialogs[pending.kind].label" @confirm="confirm"
    />
  </q-page>
</template>
