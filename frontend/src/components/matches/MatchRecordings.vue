<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../api/client'
import { useSession } from '../../composables/useSession'
import type { MatchRecording } from '../../types/api'
import ConfirmAction from '../common/ConfirmAction.vue'
import RecordingShare from './RecordingShare.vue'

const props = defineProps<{ recordings: MatchRecording[] }>()
const emit = defineEmits<{ saved: [] }>()
const { submit } = useSession()
const selectedId = ref<number | null>(null)
const failedId = ref<number | null>(null)
const busy = ref(false)
const error = ref('')
const confirmation = ref(false)
const pending = ref<MatchRecording>()
const selected = computed(() => props.recordings.find(recording => recording.id === selectedId.value && recording.can_play))
const needMarks = computed(() => props.recordings.filter(recording => recording.missing_periods.length))

function fileSize(bytes: number | null) {
  if (!bytes) return ''
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB` : `${Math.round(bytes / 1024 ** 2)} MB`
}

function play(id: number) {
  failedId.value = null
  selectedId.value = id
}

async function change(id: number, action: 'retry' | 'delete') {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await submit(`/videos/${id}/${action}`)
    emit('saved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    confirmation.value = false
    busy.value = false
  }
}
</script>

<template>
  <section aria-labelledby="recordings-title">
    <h2 id="recordings-title" class="text-h6 q-mb-md">Nagrania</h2>
    <q-banner v-if="error" class="error-banner q-mb-md" role="alert">{{ error }}</q-banner>
    <q-banner v-if="needMarks.length" class="notice-warning q-mb-md" role="status">
      <strong>Ustaw początki kwart, żeby klipy miały kwartę i czas.</strong>
      Do tego czasu klipy z tych nagrań mają kwartę „nieustaloną” (wycinanie działa).
      <ul class="q-mt-sm q-mb-none">
        <li v-for="recording in needMarks" :key="recording.id">
          <RouterLink :to="{ name: 'recording', params: { id: recording.id }, hash: '#poczatki-kwart' }">{{ recording.name }}</RouterLink>
          — brakuje: {{ recording.missing_periods.join(', ') }}
        </li>
      </ul>
    </q-banner>
    <p v-if="!recordings.length" class="muted">Brak nagrań. Wgraj plik poniżej.</p>
    <q-list v-else bordered separator class="rounded-borders">
      <q-item v-for="recording in recordings" :key="recording.id" class="recording-row">
        <q-item-section>
          <q-item-label>{{ recording.name }}</q-item-label>
          <q-item-label caption class="recording-facts">
            <span v-if="recording.size_mb">{{ recording.size_mb }} MB</span>
            <span v-if="recording.duration">{{ recording.duration }}</span>
            <span>zawiera: {{ recording.content }}</span>
          </q-item-label>
          <q-item-label caption>{{ recording.purged ? 'Pełne nagranie zostało usunięte' : recording.status }}</q-item-label>
          <q-item-label v-if="recording.progress !== null" caption class="recording-progress">
            <q-linear-progress :value="recording.progress / 100" rounded size="8px" aria-label="Postęp konwersji" class="q-my-xs" />
            Konwersja: {{ recording.progress }}%
          </q-item-label>
          <q-item-label v-else-if="recording.queue_note" caption>{{ recording.queue_note }}</q-item-label>
          <q-item-label v-if="recording.status_key === 'queued' || recording.status_key === 'processing'" caption>
            Po konwersji oryginał jest usuwany — zostaje wersja robocza.
          </q-item-label>
          <q-item-label v-if="recording.purged" caption>Klipy zostają.</q-item-label>
          <q-item-label v-else-if="recording.expires_on" caption class="recording-expiry" :class="{ 'expiry-soon': recording.expiry_note }">
            <template v-if="recording.expiry_note">{{ recording.expiry_note.charAt(0).toUpperCase() + recording.expiry_note.slice(1) }} (do {{ recording.expires_on }}).</template>
            <template v-else>Pełne nagranie dostępne do {{ recording.expires_on }}.</template>
          </q-item-label>
          <q-item-label v-if="recording.can_download" caption>Pobierany plik to wersja robocza 720p, nie oryginał.</q-item-label>
          <q-item-label v-if="recording.problem" caption class="text-negative">{{ recording.problem }}</q-item-label>
          <div v-if="recording.can_edit || recording.can_delete" class="row q-gutter-xs">
            <q-btn v-if="recording.can_edit" flat dense label="Edytuj nagranie" :to="{ name: 'recording-edit', params: { id: recording.id } }" />
            <q-btn v-if="recording.can_retry" flat dense color="primary" label="Ponów konwersję" :disable="busy" @click="change(recording.id, 'retry')" />
            <q-btn v-if="recording.can_delete" flat dense color="negative" label="Usuń nagranie" :disable="busy" @click="pending = recording; confirmation = true" />
          </div>
          <RecordingShare v-if="recording.sharing" :id="recording.id" :sharing="recording.sharing" @saved="emit('saved')" />
        </q-item-section>
        <q-item-section v-if="recording.can_play" side class="recording-actions">
          <q-btn dense unelevated color="primary" label="Otwórz analizę" :to="{ name: 'recording', params: { id: recording.id } }" />
          <q-btn v-if="recording.can_download" flat dense color="primary" icon="download" :href="`/videos/${recording.id}/download`" download
            :label="`Pobierz nagranie${recording.download_bytes ? ` (${fileSize(recording.download_bytes)})` : ''}`" />
          <q-btn flat dense color="primary" icon="play_arrow" label="Podgląd" :aria-pressed="selected?.id === recording.id" @click="play(recording.id)" />
        </q-item-section>
      </q-item>
    </q-list>
    <div v-if="selected" class="q-mt-md">
      <div class="row items-center justify-between q-mb-sm">
        <p class="q-mb-none">{{ selected.name }}</p>
        <q-btn flat dense color="primary" label="Otwórz analizę ze znacznikami"
          :to="{ name: 'recording', params: { id: selected.id } }" />
      </div>
      <q-banner v-if="failedId === selected.id" class="error-banner" role="alert">
        Nie udało się odtworzyć nagrania.
      </q-banner>
      <video
        v-else
        :key="selected.id"
        :src="`/videos/${selected.id}/stream`"
        :aria-label="selected.name"
        class="recording-player"
        controls
        playsinline
        preload="metadata"
        @error="failedId = selected.id"
      />
    </div>
    <ConfirmAction v-if="pending" v-model="confirmation" title="Usunąć nagranie?" message="Klipy wycięte z tego nagrania zostaną usunięte." label="Usuń nagranie" :busy="busy" @confirm="change(pending.id, 'delete')" />
  </section>
</template>

<style scoped>
.recording-player {
  display: block;
  width: 100%;
  max-height: 65vh;
  background: var(--player-frame);
  border-radius: var(--radius-control);
}

.recording-actions { gap: 4px; }
.expiry-soon { color: var(--text-warning); }
.recording-facts { display: flex; flex-wrap: wrap; gap: 0 12px; }
@media (max-width: 599px) {
  .recording-row { display: grid; gap: 10px; }
  .recording-actions { flex-direction: row; flex-wrap: wrap; justify-content: flex-start; padding-left: 0; }
  .recording-actions .q-btn { min-height: 44px; padding-inline: 10px; }
}
</style>
