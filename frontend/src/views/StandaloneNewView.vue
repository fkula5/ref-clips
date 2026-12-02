<script setup lang="ts">
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import TagPicker from '../components/clips/TagPicker.vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Upload, DetailedError } from 'tus-js-client'
import { ApiError, errorMessage, request } from '../api/client'
import { fetchConversion, fetchStandaloneForm, fetchUploadSpace } from '../api/standalone'
import type { StandaloneForm, UploadSpace } from '../api/standalone'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'

const router = useRouter()
const route = useRoute()
const { csrfHeaders, user } = useSession()
const { data: form, loading, error: loadError, refresh } = useResource<StandaloneForm>(() => '/clips/new')
const fields = reactive({
  league: '', function: '', referee_user: '', referee_name: '',
  category_id: '', custom_category: '', description: '', tag_ids: [] as string[],
})
const file = ref<File | null>(null)
const fileProblem = ref('')
const spaceNote = ref('')
const checking = ref(false)
const uploading = ref(false)
const progress = ref(0)
const status = ref('')
const error = ref('')
const unfinished = ref('')
const converting = ref<{ percent: number | null; message: string } | null>(null)
const conversionError = ref('')
let active: Upload | undefined
let attempt = 0
let poller: AbortController | undefined

const crew = computed(() => fields.function === 'crew')
const customCategory = computed(() => form.value?.categories.some(c => c.value === fields.category_id && c.custom) ?? false)
const busy = computed(() => uploading.value || converting.value !== null)
const maxMinutes = computed(() => Math.floor((form.value?.max_seconds ?? 0) / 60))
const maxMb = computed(() => Math.floor((form.value?.max_bytes ?? 0) / 1048576))
const required = (value: string) => Boolean(value) || 'Wybierz wartość.'
const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.round(seconds) % 60).padStart(2, '0')}`
const megabytes = (bytes: number) => (bytes / 1048576).toFixed(bytes >= 10485760 ? 0 : 1)

watch(form, data => { if (data) fields.referee_user = data.values.referee_user }, { once: true })

function durationProblem(selected: File, maxSeconds: number): Promise<string> {
  return new Promise(resolve => {
    const probe = document.createElement('video')
    const url = URL.createObjectURL(selected)
    const done = (problem: string) => { URL.revokeObjectURL(url); probe.removeAttribute('src'); resolve(problem) }
    const timer = setTimeout(() => done(''), 5000)
    probe.preload = 'metadata'
    probe.onloadedmetadata = () => {
      clearTimeout(timer)
      const total = Math.round(probe.duration)
      done(Number.isFinite(total) && total > maxSeconds + 0.5
        ? `Klip trwa ${clock(total)}, a najdłuższy dozwolony to ${clock(maxSeconds)}. Przytnij plik przed wgraniem.` : '')
    }
    probe.onerror = () => { clearTimeout(timer); done('') }
    probe.src = url
  })
}

function sizeProblem(selected: File, space: UploadSpace | null, max: number): string {
  if (selected.size > max) return `Plik ma ${megabytes(selected.size)} MB — limit to ${Math.floor(max / 1048576)} MB. Przytnij albo zmniejsz plik.`
  const resumes = space?.active && space.active.filename === selected.name && space.active.size === selected.size
  if (space && !resumes && selected.size > space.acceptable_bytes) {
    return `Na serwerze zmieści się teraz plik do ${space.acceptable_label}. Spróbuj później.`
  }
  return ''
}

async function pick(selected: File | null) {
  fileProblem.value = ''
  spaceNote.value = ''
  file.value = selected
  const settings = form.value
  if (!selected || !settings) return
  checking.value = true
  const current = selected
  try {
    const space = await fetchUploadSpace().catch(() => null)
    if (file.value !== current) return
    // A clip is small: the note about free space only matters when even that would not fit.
    spaceNote.value = space && space.acceptable_bytes < settings.max_bytes ? space.note : ''
    const problem = sizeProblem(current, space, settings.max_bytes) || await durationProblem(current, settings.max_seconds)
    if (file.value === current) fileProblem.value = problem
  } finally {
    if (file.value === current) checking.value = false
  }
}

function metadata(selected: File) {
  return {
    filename: selected.name, standalone: '1', league: fields.league, function: fields.function,
    referee_user: crew.value ? '' : fields.referee_user, referee_name: crew.value ? '' : fields.referee_name.trim(),
    category_id: fields.category_id, custom_category: customCategory.value ? fields.custom_category.trim() : '',
    description: fields.description.trim(), tags: fields.tag_ids.join(','),
  }
}

function problemText(err: unknown) {
  const body = err instanceof DetailedError ? err.originalResponse?.getBody() : null
  try {
    const detail: unknown = JSON.parse(body || '{}').detail
    if (typeof detail === 'string') return detail
  } catch { /* not JSON */ }
  return err instanceof ApiError ? err.message : 'Przesyłanie zatrzymane. Spróbuj ponownie.'
}

async function start() {
  const selected = file.value
  const settings = form.value
  if (!selected || !settings || busy.value) return
  if (fileProblem.value || checking.value) return
  error.value = ''
  status.value = ''
  unfinished.value = ''
  const current = ++attempt
  uploading.value = true
  progress.value = 0
  try {
    const headers = await csrfHeaders()
    if (attempt !== current) return
    const upload = new Upload(selected, {
      endpoint: '/uploads/',
      chunkSize: settings.chunk_bytes,
      headers,
      retryDelays: [0, 1000, 3000, 5000, 10000, 20000, 30000],
      storeFingerprintForResuming: true,
      removeFingerprintOnSuccess: true,
      fingerprint: async () => JSON.stringify(['standalone', user.value?.id, selected.name, selected.size, selected.lastModified]),
      metadata: metadata(selected),
      onShouldRetry(err) {
        if (err instanceof ApiError) return err.status === 0 || err.status >= 500
        const code = err.originalResponse?.getStatus()
        return code === undefined || code === 423 || (code >= 500 && code !== 501 && code !== 507)
          || (code === 409 && err.originalRequest?.getMethod() === 'PATCH')
      },
      onProgress(sent, total) {
        if (attempt === current) progress.value = total ? sent / total : 0
      },
      onSuccess() {
        if (attempt !== current) return
        active = undefined
        uploading.value = false
        void track(upload.url ?? '')
      },
      onError(err) {
        if (attempt !== current) return
        const prior = err instanceof DetailedError ? err.originalResponse?.getHeader('X-Active-Upload') : null
        if (prior && /^\/uploads\/[A-Za-z0-9_-]+$/.test(prior)) unfinished.value = prior
        error.value = problemText(err)
        active = undefined
        uploading.value = false
      },
    })
    active = upload
    const previous = (await upload.findPreviousUploads()).find(item => item.metadata?.standalone === '1')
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
    status.value = 'Przesyłanie wstrzymane. Wybierz ten sam plik i kliknij „Wgraj klip”, aby je wznowić.'
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    uploading.value = false
  }
}

async function cancelPrevious() {
  if (!unfinished.value) return
  error.value = ''
  try {
    await request(unfinished.value, { method: 'DELETE', headers: { ...await csrfHeaders(), 'Tus-Resumable': '1.0.0' } })
    unfinished.value = ''
    status.value = 'Poprzednie wgrywanie zostało przerwane. Kliknij „Wgraj klip” ponownie.'
  } catch (err) {
    error.value = errorMessage(err)
  }
}

async function track(url: string) {
  const path = new URL(url, location.origin).pathname
  if (!path.startsWith('/uploads/')) { error.value = 'Nieprawidłowy adres przesyłania.'; return }
  converting.value = { percent: null, message: 'Klip czeka w kolejce do konwersji…' }
  conversionError.value = ''
  poller = new AbortController()
  const { signal } = poller
  while (!signal.aborted) {
    try {
      const state = await fetchConversion(path, signal)
      if (state.state === 'ready' && state.clip_id) {
        await router.replace({ name: 'clip-detail', params: { id: state.clip_id } })
        return
      }
      if (state.state === 'error') {
        conversionError.value = state.message || 'Konwersja się nie powiodła.'
        converting.value = null
        return
      }
      converting.value = state.state === 'converting'
        ? { percent: state.percent ?? 0, message: 'Konwersja klipu…' }
        : { percent: null, message: 'Klip czeka w kolejce do konwersji…' }
    } catch (err) {
      if (signal.aborted) return
      if (err instanceof ApiError && (err.status === 404 || err.status === 410)) {
        conversionError.value = 'Klip został usunięty.'
        converting.value = null
        return
      }
      if (err instanceof ApiError && err.status === 401) { await router.replace({ name: 'login', query: { next: route.fullPath } }); return }
    }
    await new Promise(resolve => setTimeout(resolve, 2000))
  }
}

function warn(event: BeforeUnloadEvent) {
  if (uploading.value) event.preventDefault()
}

onMounted(() => window.addEventListener('beforeunload', warn))
onBeforeUnmount(() => {
  ++attempt
  window.removeEventListener('beforeunload', warn)
  poller?.abort()
  void active?.abort().catch(() => undefined)
})
</script>

<template>
  <q-page class="matches-page document-page">
    <q-btn flat dense color="primary" icon="arrow_back" label="Klipy" :to="{ name: 'clips' }" class="q-mb-lg" />
    <header class="page-heading"><h1>Dodaj klip bez meczu</h1></header>
    <p class="muted">Wgraj gotowy, już przycięty film z jedną sytuacją — np. na szkolenie. Aplikacja go nie przycina: klip to cały plik
      <template v-if="form">(do {{ maxMinutes }} min i {{ maxMb }} MB)</template>. Powstanie bez meczu, ale będzie na liście klipów, w profilu sędziego,
      można go oceniać, komentować, dodać do zestawu i udostępnić.</p>
    <LoadingSkeleton v-if="loading && !form" variant="form" label="Ładowanie formularza klipu" />
    <q-banner v-if="loadError" class="error-banner q-mb-md" role="alert">
      {{ loadError }}
      <template v-if="!form" #action><q-btn flat label="Ponów" @click="refresh" /></template>
    </q-banner>
    <q-card v-if="form" flat bordered>
      <q-form @submit="start">
        <q-card-section class="form-stack">
          <div>
            <q-file :model-value="file" outlined clearable label="Plik wideo" accept="video/*,.mkv,.mov,.mp4,.avi,.ts"
              :hint="`Najwyżej ${maxMinutes} min i ${maxMb} MB`" :disable="busy" :rules="[v => Boolean(v) || 'Wybierz plik wideo.']"
              @update:model-value="pick" />
            <p v-if="spaceNote" class="text-warning q-mt-xs q-mb-none" role="status">{{ spaceNote }}</p>
            <p v-if="fileProblem" class="text-negative q-mt-xs q-mb-none" role="alert">{{ fileProblem }}</p>
            <p v-if="checking" class="muted q-mt-xs q-mb-none" role="status">Sprawdzanie pliku…</p>
          </div>
          <div>
            <q-select v-model="fields.league" :options="form.levels" emit-value map-options outlined label="Liga" :rules="[required]" :disable="busy" />
            <p v-if="!form.levels.length" class="muted q-mt-xs q-mb-none">
              Lista lig jest pusta.
              <RouterLink v-if="form.can_manage_leagues" :to="{ name: 'administration', params: { section: 'leagues' } }">Dodaj ligę</RouterLink>
              <template v-else>Poproś trenera lub administratora o dodanie lig.</template>
            </p>
          </div>
          <fieldset class="plain-group">
            <legend>Kto gwiżdże w klipie</legend>
            <q-option-group v-model="fields.function" :options="form.functions" type="radio" :disable="busy" />
          </fieldset>
          <div v-if="fields.function && !crew" class="row q-col-gutter-md">
            <q-select v-model="fields.referee_user" class="col-12 col-sm-6" :options="form.referees" emit-value map-options outlined clearable label="Konto sędziego" :disable="busy" />
            <q-input v-model="fields.referee_name" class="col-12 col-sm-6" outlined label="albo imię i nazwisko (sędzia bez konta)" maxlength="100" :disable="busy" />
          </div>
          <q-select v-model="fields.category_id" :options="form.categories" emit-value map-options outlined label="Kategoria" :rules="[required]" :disable="busy" />
          <q-input v-if="customCategory" v-model="fields.custom_category" outlined label="Nazwa własnej kategorii" maxlength="100" :disable="busy" />
          <TagPicker v-if="form.tags.length" v-model="fields.tag_ids" :choices="form.tags" legend="Tagi" :disabled="busy" />
          <q-input v-model="fields.description" outlined type="textarea" label="Opis (opcjonalnie)" maxlength="2000" :disable="busy" />
        </q-card-section>
        <q-separator />
        <q-card-section class="form-stack">
          <q-banner v-if="error" class="error-banner" role="alert">{{ error }}</q-banner>
          <q-btn v-if="unfinished && !uploading" outline color="negative" label="Przerwij poprzednie wgrywanie" @click="cancelPrevious" />
          <p v-if="status" role="status">{{ status }}</p>
          <div v-if="uploading">
            <q-linear-progress :value="progress" size="10px" aria-label="Postęp wgrywania klipu" />
            <p class="muted q-mt-xs q-mb-none" role="status">Wgrywanie: {{ Math.floor(progress * 100) }}%</p>
          </div>
          <div v-if="converting" role="status">
            <p class="q-mb-xs">{{ converting.message }}</p>
            <q-linear-progress v-if="converting.percent !== null" :value="converting.percent / 100" size="10px" aria-label="Postęp konwersji klipu" />
            <q-linear-progress v-else indeterminate size="10px" aria-label="Oczekiwanie na konwersję" />
          </div>
          <q-banner v-if="conversionError" class="error-banner" role="alert">
            Konwersja się nie powiodła. {{ conversionError }}
          </q-banner>
          <div class="row q-gutter-sm">
            <q-btn type="submit" color="primary" label="Wgraj klip" :disable="busy || checking || Boolean(fileProblem)" />
            <q-btn v-if="uploading" flat label="Wstrzymaj" @click="pause" />
            <q-btn flat label="Anuluj" :disable="busy" :to="{ name: 'clips' }" />
          </div>
          <p class="muted">Wgrywanie można przerwać i wznowić: wybierz ten sam plik i kliknij „Wgraj klip”.
            Po wgraniu plik jest konwertowany tak jak nagrania — postęp zobaczysz tutaj, a potem otworzy się strona klipu.</p>
        </q-card-section>
      </q-form>
    </q-card>
  </q-page>
</template>

<style scoped>
.form-stack { display: grid; gap: 16px; }
.plain-group { min-width: 0; margin: 0; padding: 0; border: 0; }
.plain-group legend { padding: 0; margin-bottom: 4px; font-size: 0.9rem; color: var(--text-muted); }
</style>
