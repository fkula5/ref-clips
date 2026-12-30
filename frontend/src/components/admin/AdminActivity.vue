<script setup lang="ts">
import LoadingSkeleton from '../common/LoadingSkeleton.vue'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useResource } from '../../composables/useResource'
import ConfirmAction from '../common/ConfirmAction.vue'
import MetaRow from '../common/MetaRow.vue'

interface UploadRow {
  handle: string; user: string; match_id: number | null; match: string; filename: string; size: number; offset: number
  percent: number; speed: number | null; updated: string; idle: boolean; reserved: number; expires: string; archived: boolean
}
interface JobRow {
  id: number; kind: string; name: string; match_id: number | null; match: string; owner: string; state: string
  percent: number; since: string; seconds: string; finished: string; error: string; held: boolean
}
interface ActivityData {
  room: { free: number; reserved: number; acceptable: number }
  worker: { state: string; label: string }
  workers: { role: string; name: string; state: string; label: string }[]
  idle_minutes: number; failure_days: number
  uploads: UploadRow[]; jobs: JobRow[]; failures: JobRow[]
}

const { data, loading, error, saving, refresh, save } = useResource<ActivityData>(() => '/admin/activity')
const notice = ref('')
const cancelling = ref<UploadRow | null>(null)
const confirmCancel = ref(false)
let timer: ReturnType<typeof setInterval> | undefined

const bytes = new Intl.NumberFormat('pl-PL', { maximumFractionDigits: 1 })
function size(value: number) {
  if (value >= 1024 ** 3) return `${bytes.format(value / 1024 ** 3)} GB`
  if (value >= 1024 ** 2) return `${bytes.format(value / 1024 ** 2)} MB`
  return `${bytes.format(value / 1024)} KB`
}
const speed = (value: number | null) => value === null ? 'brak' : `${size(value)}/s`

function poll() {
  if (!document.hidden && !loading.value && !saving.value) refresh()
}

function visible() {
  if (!document.hidden) poll()
}

onMounted(() => {
  timer = setInterval(poll, 5000)
  document.addEventListener('visibilitychange', visible)
})
onBeforeUnmount(() => {
  clearInterval(timer)
  document.removeEventListener('visibilitychange', visible)
})

function askCancel(row: UploadRow) {
  cancelling.value = row
  confirmCancel.value = true
}

async function cancel() {
  const row = cancelling.value
  if (!row) return
  const result = await save<{ notice: string }>('/admin/activity/uploads/cancel', { upload_id: row.handle })
  confirmCancel.value = false
  if (result) {
    notice.value = result.notice
    refresh()
  }
}
</script>

<template>
  <section>
    <h2 class="text-h5 q-mb-sm">Trwające</h2>
    <p class="muted">Co dzieje się teraz: wgrywane pliki i kolejka konwersji. Widok odświeża się sam co 5 sekund, gdy karta jest widoczna.</p>
    <LoadingSkeleton v-if="loading && !data" variant="detail" label="Ładowanie bieżącej aktywności" />
    <q-banner v-if="notice" class="notice-success q-my-md" role="status">{{ notice }}</q-banner>
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">
      {{ error }}
      <template #action><q-btn flat label="Ponów" @click="refresh" /></template>
    </q-banner>
    <template v-if="data">
      <q-card flat bordered class="q-mb-lg">
        <q-list separator aria-label="Podsumowanie">
          <q-item><q-item-section>Wolne miejsce</q-item-section><q-item-section side>{{ size(data.room.free) }}</q-item-section></q-item>
          <q-item><q-item-section>Zarezerwowane (aktywne uploady i konwersje)</q-item-section><q-item-section side>{{ size(data.room.reserved) }}</q-item-section></q-item>
          <q-item><q-item-section>Największy plik, jaki nowy upload może teraz zająć</q-item-section><q-item-section side>{{ size(data.room.acceptable) }}</q-item-section></q-item>
          <q-item v-for="w in data.workers" :key="w.role">
            <q-item-section>{{ w.name }}</q-item-section>
            <q-item-section side><q-badge class="state-badge" :data-status="w.state === 'ok' ? 'ready' : 'error'" :label="w.label" /></q-item-section>
          </q-item>
        </q-list>
      </q-card>

      <h3 class="text-h6">Wgrywane pliki ({{ data.uploads.length }})</h3>
      <p v-if="!data.uploads.length" class="muted">Nic się teraz nie wgrywa.</p>
      <template v-else>
        <p class="muted">Wgrywanie bez aktywności dłużej niż {{ data.idle_minutes }} min jest „bezczynne”: nie blokuje już miejsca na dysku, ale można je jeszcze wznowić do czasu usunięcia.</p>
        <q-list bordered separator class="surface-panel rounded-borders q-mb-lg" aria-label="Wgrywane pliki">
          <q-item v-for="up in data.uploads" :key="up.handle" :data-state="up.idle ? 'idle' : 'active'">
            <q-item-section>
              <q-item-label class="meta-row"><strong>{{ up.filename || 'brak nazwy' }}</strong><span>{{ up.user }}</span></q-item-label>
              <q-item-label caption>
                <RouterLink v-if="up.match_id" :to="{ name: 'match-detail', params: { id: up.match_id } }">{{ up.match }}</RouterLink>
                <template v-else>{{ up.match }}</template>
              </q-item-label>
              <q-linear-progress :value="up.percent / 100" size="8px" class="q-my-xs" :aria-label="`Postęp wgrywania pliku ${up.filename}`" />
              <q-item-label caption><MetaRow :items="[`${up.percent}% (${size(up.offset)} z ${size(up.size)})`, `prędkość ${speed(up.speed)}`]" /></q-item-label>
              <q-item-label caption>
                <MetaRow :items="[`Ostatnia aktywność: ${up.updated}`, `rezerwacja: ${up.reserved ? size(up.reserved) : 'brak'}`]" />
              </q-item-label>
              <div class="row items-center q-gutter-sm q-mt-xs">
                <q-badge v-if="up.archived" class="state-badge" data-status="queued" label="organizacja zarchiwizowana" />
                <q-badge v-else-if="up.idle" class="state-badge" data-status="queued" label="bezczynny" />
                <q-badge v-else class="state-badge" data-status="ready" label="aktywny" />
                <span v-if="up.idle && !up.archived" class="text-caption muted">zniknie {{ up.expires }}</span>
                <q-btn v-if="!up.archived" flat dense color="negative" label="Anuluj" :aria-label="`Anuluj wgrywanie pliku ${up.filename}`" :disable="saving" @click="askCancel(up)" />
              </div>
            </q-item-section>
          </q-item>
        </q-list>
      </template>

      <h3 class="text-h6">Kolejka konwersji</h3>
      <p v-if="!data.jobs.length" class="muted">Kolejka konwersji jest pusta.</p>
      <q-list v-else bordered separator class="surface-panel rounded-borders q-mb-lg" aria-label="Kolejka konwersji">
        <q-item v-for="job in data.jobs" :key="job.id" :data-state="job.state">
          <q-item-section>
            <q-item-label class="meta-row"><strong>{{ job.kind }}</strong><span>{{ job.name }}</span></q-item-label>
            <q-item-label caption class="meta-row">
              <span><RouterLink v-if="job.match_id" :to="{ name: 'match-detail', params: { id: job.match_id } }">{{ job.match }}</RouterLink><template v-else>{{ job.match }}</template></span>
              <span>właściciel: {{ job.owner }}</span>
            </q-item-label>
            <template v-if="job.state === 'running'">
              <q-linear-progress :value="job.percent / 100" size="8px" class="q-my-xs" :aria-label="`Postęp zadania: ${job.name}`" />
              <q-item-label caption><MetaRow :items="[`${job.percent}%`, `trwa ${job.seconds} (od ${job.since})`]" /></q-item-label>
            </template>
            <q-item-label v-else caption>czeka {{ job.seconds }} (od {{ job.since }})</q-item-label>
            <div class="q-mt-xs">
              <q-badge v-if="job.state === 'running'" class="state-badge" data-status="converting" label="w toku" />
              <q-badge v-else class="state-badge" data-status="queued" :label="job.held ? 'wstrzymane: organizacja zarchiwizowana' : 'czeka'" />
            </div>
          </q-item-section>
        </q-item>
      </q-list>

      <h3 class="text-h6">Niedawne błędy ({{ data.failure_days }} dni)</h3>
      <p v-if="!data.failures.length" class="muted">Brak błędów konwersji.</p>
      <q-list v-else bordered separator class="surface-panel rounded-borders" aria-label="Niedawne błędy">
        <q-item v-for="job in data.failures" :key="job.id">
          <q-item-section>
            <q-item-label class="meta-row"><strong>{{ job.kind }}</strong><span>{{ job.name }}</span></q-item-label>
            <q-item-label caption class="meta-row">
              <span>{{ job.finished }}</span>
              <span><RouterLink v-if="job.match_id" :to="{ name: 'match-detail', params: { id: job.match_id } }">{{ job.match }}</RouterLink><template v-else>{{ job.match }}</template></span>
              <span>właściciel: {{ job.owner }}</span>
            </q-item-label>
            <q-item-label class="text-negative">{{ job.error }}</q-item-label>
          </q-item-section>
        </q-item>
      </q-list>
    </template>
    <ConfirmAction v-if="cancelling" v-model="confirmCancel" title="Przerwać to wgrywanie?"
      :message="`Plik „${cancelling.filename}” (${cancelling.user}): część pliku zostanie usunięta, a użytkownik będzie musiał zacząć od początku.`"
      label="Przerwij wgrywanie" :busy="saving" @confirm="cancel" />
  </section>
</template>
