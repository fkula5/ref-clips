<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { Upload, DetailedError } from 'tus-js-client'
import { ApiError, errorMessage, request } from '../../api/client'
import { parseMatchNotes } from '../../api/matches'
import type { NoteParseRow } from '../../api/matches'
import { fetchUploadSpace } from '../../api/standalone'
import type { UploadSpace } from '../../api/standalone'
import { useSession } from '../../composables/useSession'
import type { MatchDetail } from '../../types/api'
import ConfirmAction from '../common/ConfirmAction.vue'

const props = defineProps<{ id: number; settings: NonNullable<MatchDetail['upload']> }>()
const emit = defineEmits<{ uploaded: [] }>()
const { csrfHeaders, user } = useSession()
const files = ref<File[] | null>(null)
const file = computed(() => files.value?.[0])
const label = ref('')
const periods = ref<string[]>([])
const notes = ref('')
const uploading = ref(false)
const progress = ref(0)
const error = ref('')
const status = ref('')
const unfinished = ref('')
const cancelling = ref(false)
const confirmation = ref(false)
const spaceNote = ref('')
const sent = ref(0)
const total = ref(0)
const cancelConfirmation = ref(false)
const leaveConfirmation = ref(false)
const notesPreview = ref<NoteParseRow[] | null>(null)
const previewError = ref('')
const previewing = ref(false)
let leaveDecision: ((leave: boolean) => void) | undefined
let active: Upload | undefined
let attempt = 0

const percent = computed(() => Math.floor(progress.value * 100))
const megabytes = (bytes: number) => (bytes / 1048576).toFixed(bytes >= 10485760 ? 0 : 1).replace('.', ',')
const readyNotes = computed(() => notesPreview.value?.filter(row => row.ok).length ?? 0)

watch(notes, () => { notesPreview.value = null; previewError.value = '' })

async function previewNotes() {
  previewError.value = ''
  notesPreview.value = null
  const text = notes.value.trimEnd()
  if (!text.trim() || previewing.value) return
  previewing.value = true
  try {
    notesPreview.value = await parseMatchNotes(props.id, text, await csrfHeaders())
  } catch (err) {
    previewError.value = `Nie udało się zrobić podglądu: ${errorMessage(err)}`
  } finally {
    previewing.value = false
  }
}

const gb = (bytes: number) => `${(Math.floor(bytes / 1073741824 * 10) / 10).toString().replace('.', ',')} GB`

// The server checks again when the upload is created; this only warns before a long transfer starts.
function sizeProblem(selected: File, space: UploadSpace | null): string {
  if (!space) return ''
  if (selected.size > space.max_bytes) return `Plik ma ${gb(selected.size)}, a limit to ${gb(space.max_bytes)}. Podziel nagranie albo zmniejsz plik.`
  const resumes = space.active && space.active.filename === selected.name && space.active.size === selected.size
  if (!resumes && selected.size > space.acceptable_bytes) {
    return `Plik ma ${gb(selected.size)}, a na serwerze zmieści się teraz plik do ${space.acceptable_label}. Spróbuj później albo zmniejsz plik.`
  }
  return ''
}

watch(file, async selected => {
  spaceNote.value = ''
  if (!selected) return
  const space = await fetchUploadSpace().catch(() => null)
  if (file.value === selected) spaceNote.value = space ? sizeProblem(selected, space) || space.note : ''
})

async function start() {
  const selected = file.value
  if (!selected || uploading.value) return
  error.value = ''
  status.value = ''
  unfinished.value = ''
  if (!selected.size || selected.size > props.settings.max_bytes) {
    error.value = 'Rozmiar pliku przekracza limit albo plik jest pusty.'
    return
  }
  uploading.value = true
  const space = await fetchUploadSpace().catch(() => null)
  const problem = sizeProblem(selected, space)
  if (problem) {
    error.value = problem
    uploading.value = false
    return
  }
  const current = ++attempt
  progress.value = 0
  sent.value = 0
  total.value = selected.size
  const content = props.settings.periods.filter(period => periods.value.includes(period)).join(',') || 'full'
  const text = notes.value.trimEnd()
  const fingerprint = JSON.stringify([user.value?.id, props.id, selected.name, selected.size, selected.lastModified, content, label.value.trim()])
  let notesSavedFor = ''

  try {
    const headers = await csrfHeaders()
    if (attempt !== current) return
    const upload = new Upload(selected, {
      endpoint: '/uploads/',
      chunkSize: props.settings.chunk_bytes,
      headers,
      retryDelays: [0, 1000, 3000, 5000, 10000, 20000, 30000],
      storeFingerprintForResuming: true,
      removeFingerprintOnSuccess: true,
      fingerprint: async () => fingerprint,
      metadata: { filename: selected.name, match_id: String(props.id), label: label.value.trim(), content },
      async onBeforeRequest(req) {
        if (!text || req.getMethod() !== 'PATCH' || !upload.url || notesSavedFor === upload.url) return
        const url = new URL(upload.url, location.origin)
        if (url.origin !== location.origin || !url.pathname.startsWith('/uploads/')) {
          throw new Error('Nieprawidłowy adres przesyłania.')
        }
        await request(`${url.pathname}/notes`, {
          method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' },
          body: JSON.stringify({ text }),
        })
        notesSavedFor = upload.url
      },
      onShouldRetry(err) {
        if (err instanceof ApiError) return err.status === 0 || err.status >= 500
        const code = err.originalResponse?.getStatus()
        return code === undefined || code === 423 || (code >= 500 && code !== 501 && code !== 507)
          || (code === 409 && err.originalRequest?.getMethod() === 'PATCH')
      },
      onProgress(done, size) {
        if (attempt !== current) return
        progress.value = size ? done / size : 0
        sent.value = done
        total.value = size
      },
      onSuccess() {
        if (attempt !== current) return
        active = undefined
        uploading.value = false
        status.value = `${selected.name}: nagranie przesłane. Konwersja ruszy w tle.`
        files.value = files.value?.slice(1) ?? null
        notes.value = ''
        notesPreview.value = null
        label.value = ''
        periods.value = []
        emit('uploaded')
      },
      onError(err) {
        if (attempt !== current) return
        const body = err instanceof DetailedError ? err.originalResponse?.getBody() : null
        const prior = err instanceof DetailedError ? err.originalResponse?.getHeader('X-Active-Upload') : null
        if (prior && /^\/uploads\/[A-Za-z0-9_-]+$/.test(prior)) unfinished.value = prior
        try {
          const detail: unknown = JSON.parse(body || '{}').detail
          error.value = typeof detail === 'string' ? detail
            : err instanceof ApiError ? err.message : 'Przesyłanie zatrzymane. Spróbuj ponownie.'
        } catch {
          error.value = 'Przesyłanie zatrzymane. Spróbuj ponownie.'
        }
        active = undefined
        uploading.value = false
      },
    })
    active = upload
    const previous = (await upload.findPreviousUploads())[0]
    if (attempt !== current) return
    if (previous) upload.resumeFromPreviousUpload(previous)
    upload.start()
  } catch (err) {
    if (attempt !== current) return
    error.value = errorMessage(err)
    active = undefined
    uploading.value = false
  }
}

async function pause() {
  ++attempt
  const upload = active
  active = undefined
  try {
    await upload?.abort()
    status.value = 'Przesyłanie wstrzymane. Możesz je wznowić.'
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    uploading.value = false
  }
}

async function cancelCurrent() {
  if (cancelling.value) return
  if (!uploading.value) {
    cancelConfirmation.value = false
    return
  }
  ++attempt
  const upload = active
  active = undefined
  cancelling.value = true
  try {
    await upload?.abort(true)
    status.value = 'Przesyłanie zostało anulowane. Przesłana część pliku została usunięta.'
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    uploading.value = false
    cancelling.value = false
    cancelConfirmation.value = false
  }
}

async function cancelPrevious() {
  if (!unfinished.value || cancelling.value) return
  cancelling.value = true
  error.value = ''
  try {
    await request(unfinished.value, {
      method: 'DELETE', headers: { ...await csrfHeaders(), 'Tus-Resumable': '1.0.0' },
    })
    unfinished.value = ''
    status.value = 'Poprzednie przesyłanie zostało anulowane.'
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    confirmation.value = false
    cancelling.value = false
  }
}

function warn(event: BeforeUnloadEvent) {
  if (uploading.value) event.preventDefault()
}

function confirmLeave(): Promise<boolean> | boolean {
  if (!uploading.value) return true
  leaveDecision?.(false)
  return new Promise<boolean>(resolve => {
    leaveDecision = resolve
    leaveConfirmation.value = true
  })
}

function decideLeave(leave: boolean) {
  leaveDecision?.(leave)
  leaveDecision = undefined
  leaveConfirmation.value = false
}

// Closing the dialog any other way (Esc, backdrop) counts as staying on the page.
watch(leaveConfirmation, open => { if (!open) decideLeave(false) })

onBeforeRouteLeave(confirmLeave)
// Another match in the same route component only changes the param, so it is not a leave for the router.
onBeforeRouteUpdate((to, from) => to.path === from.path || confirmLeave())

onMounted(() => window.addEventListener('beforeunload', warn))

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', warn)
  ++attempt
  void active?.abort().catch(() => undefined)
})
</script>

<template>
  <q-form class="q-gutter-sm q-mt-md" @submit="start">
    <h3 class="text-h6">Dodaj nagranie</h3>
    <q-file v-model="files" outlined multiple use-chips label="Pliki wideo" accept="video/*,.mkv,.mov,.mp4,.avi,.ts" :disable="uploading" />
    <p v-if="spaceNote" class="text-warning q-mb-none" role="status">{{ spaceNote }}</p>
    <p v-if="file && files && files.length > 1" class="muted">Teraz przesyłasz {{ file.name }}. Wybierz ustawienia dla każdego pliku osobno.</p>
    <q-input v-model="label" outlined label="Etykieta (opcjonalnie)" maxlength="100" :disable="uploading" />
    <q-select v-model="periods" :options="settings.periods" outlined multiple use-chips label="Kwarty w pliku" hint="Jeśli nie wybierzesz kwart, nagranie zostanie zapisane jako cały mecz." :disable="uploading" />
    <q-input v-if="settings.can_add_notes" v-model="notes" outlined type="textarea" label="Notatki do znaczników (opcjonalnie)" :maxlength="settings.notes_max_chars" :disable="uploading" />
    <div v-if="settings.can_add_notes && notes.trim()">
      <q-btn outline color="primary" label="Podgląd notatek" :loading="previewing" :disable="uploading" @click="previewNotes" />
      <p v-if="previewError" class="text-negative q-mt-sm q-mb-none" role="alert">{{ previewError }}</p>
      <div v-if="notesPreview" class="q-mt-sm">
        <p v-if="!notesPreview.length" class="muted" role="status">Brak linii do zaimportowania.</p>
        <template v-else>
          <p role="status">{{ readyNotes }} z {{ notesPreview.length }} linii zamieni się w klipy; linie bez czasu zostaną pominięte. Klipy powstaną jako nieopisane, opis zatwierdzisz później.</p>
          <q-markup-table flat bordered dense wrap-cells>
            <thead>
              <tr><th class="text-left">Linia</th><th class="text-left">Czas</th><th class="text-left">Sędzia</th><th class="text-left">Kategoria</th><th class="text-left">Opis</th><th class="text-left">Uwagi</th></tr>
            </thead>
            <tbody>
              <tr v-for="row in notesPreview" :key="row.line_no" :class="{ 'text-negative': !row.ok }">
                <td>{{ row.line_no }}</td>
                <td>{{ row.ok ? row.clock : 'brak' }}</td>
                <td>{{ row.official || 'brak' }}</td>
                <td>{{ row.category || 'brak' }}</td>
                <td>{{ row.description }}</td>
                <td>{{ row.warnings.join('; ') }}</td>
              </tr>
            </tbody>
          </q-markup-table>
        </template>
      </div>
    </div>
    <q-banner v-if="error" class="error-banner" role="alert">{{ error }}</q-banner>
    <p v-if="status" role="status">{{ status }}</p>
    <div v-if="uploading">
      <q-linear-progress :value="progress" size="8px" aria-label="Postęp przesyłania nagrania" :aria-valuetext="`${percent}%`" />
      <p class="q-mt-xs q-mb-none" aria-hidden="true">{{ percent }}% ({{ megabytes(sent) }} / {{ megabytes(total) }} MB)</p>
    </div>
    <div class="row q-gutter-sm">
      <q-btn type="submit" color="primary" label="Prześlij nagranie" :disable="!file || uploading" />
      <q-btn v-if="uploading" flat label="Wstrzymaj" :disable="cancelling" @click="pause" />
      <q-btn v-if="uploading" flat color="negative" label="Anuluj przesyłanie" :disable="cancelling" @click="cancelConfirmation = true" />
      <q-btn v-if="unfinished && !uploading" flat color="negative" label="Anuluj poprzednie przesyłanie" @click="confirmation = true" />
    </div>
    <ConfirmAction v-model="confirmation" title="Anulować niedokończone przesyłanie?" message="Przesłana część poprzedniego pliku zostanie usunięta." label="Anuluj przesyłanie" :busy="cancelling" @confirm="cancelPrevious" />
    <ConfirmAction v-model="cancelConfirmation" title="Anulować przesyłanie?" message="Przesłana dotąd część pliku zostanie usunięta, a przesyłanie trzeba będzie zacząć od początku." label="Tak, anuluj" :busy="cancelling" @confirm="cancelCurrent" />
    <ConfirmAction v-model="leaveConfirmation" title="Opuścić stronę?" message="Trwa przesyłanie nagrania. Jeśli wyjdziesz, zostanie wstrzymane. Wznowisz je, wybierając ten sam plik i klikając „Prześlij nagranie”." label="Wyjdź" :busy="false" @confirm="decideLeave(true)" />
  </q-form>
</template>
