<script setup lang="ts">
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage } from '../api/client'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'
import ClipDescriptionForm from '../components/clips/ClipDescriptionForm.vue'
import ConfirmAction from '../components/common/ConfirmAction.vue'
import MediaPlayer from '../components/common/MediaPlayer.vue'
import type { ClipDetail, SelectOption } from '../types/api'

interface QueueItem {
  id: number; time: string; period: string; blocked: boolean; video: string | null
  author: string | null; status: string; status_label: string; proposal: boolean
}

interface QueueData {
  can_edit: boolean
  match: { id: number; title: string }
  length: number
  position: number | null
  next_id: number | null
  recordings: SelectOption[]
  players: SelectOption[]
  scope: { id: number; label: string } | null
  queue: QueueItem[]
  current: {
    id: number; time: string; editor: NonNullable<ClipDetail['editor']>;
    video_id: number; video: string | null; period: string | null; can_delete: boolean
    preview: { kind: 'none' | 'file' | 'draft'; src?: string; start?: number; end?: number };
    problem: { message: string; can_recut: boolean } | null; proposal: string
  } | null
}

const route = useRoute()
const router = useRouter()
const session = useSession()
const { data, loading, error, refresh } = useResource<QueueData>(() => {
  const params = new URLSearchParams()
  for (const name of ['clip', 'video_id']) {
    const value = route.query[name]
    if (typeof value === 'string' && value) params.set(name, value)
  }
  return `/matches/${route.params.id}/describe?${params}`
})
const player = ref<InstanceType<typeof MediaPlayer>>()
const form = ref<{ submit: () => void }>()
const confirmDelete = ref(false)
const working = ref(false)
const actionError = ref('')

async function next() {
  const id = data.value?.next_id
  if (id) await router.replace({ query: { ...route.query, clip: String(id) } })
  else if (route.query.clip) await router.replace({ query: { ...route.query, clip: undefined } })
  else refresh()
}

async function clipAction(action: 'recut' | 'delete') {
  const current = data.value?.current
  if (!current || working.value) return
  working.value = true
  actionError.value = ''
  try {
    const video = typeof route.query.video_id === 'string' && route.query.video_id ? `&video_id=${route.query.video_id}` : ''
    await session.submit(action === 'delete' ? `/clips/${current.id}/delete?context=describe${video}` : `/clips/${current.id}/recut`)
    confirmDelete.value = false
    if (action === 'delete') await next()
    else refresh()
  } catch (err) {
    actionError.value = errorMessage(err)
    confirmDelete.value = false
  } finally {
    working.value = false
  }
}

function seekStart() {
  const start = data.value?.current?.preview.start
  if (start !== undefined) player.value?.seek(start)
}

function pauseAtEnd(time: number) {
  const end = data.value?.current?.preview.end
  if (end !== undefined && time >= end) player.value?.element()?.pause()
}

function togglePlay() {
  const element = player.value?.element()
  if (!element) return
  if (!element.paused) { element.pause(); return }
  const { start, end } = data.value?.current?.preview ?? {}
  // A draft preview that sits at its end (or before its start) would pause again at once.
  if (start !== undefined && end !== undefined && (element.currentTime >= end - 0.05 || element.currentTime < start)) player.value?.seek(start)
  void element.play().catch(() => undefined)
}

function restart() {
  const element = player.value?.element()
  if (!element) return
  player.value?.seek(data.value?.current?.preview.start ?? 0)
  void element.play().catch(() => undefined)
}

function keyboard(event: KeyboardEvent) {
  if (!data.value?.current || event.isComposing || event.defaultPrevented || working.value || confirmDelete.value) return
  const target = event.target instanceof HTMLElement ? event.target : document.body
  // The player's own controls and Quasar overlays handle their keys themselves.
  if (target.closest('video-player, .q-dialog, .q-menu')) return
  const typing = target.closest('input:not([type=radio], [type=checkbox], [type=button], [type=submit]), textarea, select, [role="combobox"], [contenteditable]')
  const submit = () => {
    if (!form.value) return false
    event.preventDefault()
    event.stopPropagation()
    form.value.submit()
    return true
  }
  if (typing) {
    const multiline = typing.tagName === 'TEXTAREA' && !event.ctrlKey && !event.metaKey
    // An open Quasar select uses Enter to pick the highlighted option.
    if (event.key === 'Enter' && !multiline && typing.getAttribute('aria-expanded') !== 'true') submit()
    return
  }
  if (event.ctrlKey || event.metaKey || event.altKey) return
  if (event.key === ' ' && target.closest('input[type=checkbox], [role=checkbox], [role=radio]')) return
  if (target.closest('button, a')) return
  if (event.key === 'Enter') submit()
  else if (event.key === ' ') { event.preventDefault(); togglePlay() }
  else if (event.key === 'r' || event.key === 'R') { event.preventDefault(); restart() }
}

// Capture phase: the classic screen decides before Quasar's select opens its menu on Enter.
onMounted(() => window.addEventListener('keydown', keyboard, true))
onUnmounted(() => window.removeEventListener('keydown', keyboard, true))
</script>

<template>
  <q-page class="matches-page">
    <q-btn flat label="Wróć do meczu" :to="{ name: 'match-detail', params: { id: route.params.id } }" />
    <header class="page-heading"><div><h1>Opisywanie znaczników</h1><p v-if="data">{{ data.match.title }}</p></div></header>
    <LoadingSkeleton v-if="loading && !data" variant="media" label="Ładowanie kolejki opisywania" />
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">{{ error }}</q-banner>
    <template v-if="data">
      <q-select v-if="data.recordings.length > 1" :model-value="typeof route.query.video_id === 'string' ? route.query.video_id : ''" :options="[{ value: '', label: 'Wszystkie nagrania' }, ...data.recordings]" emit-value map-options outlined label="Nagranie" class="q-mb-md" @update:model-value="video_id => router.replace({ query: { video_id: video_id || undefined } })" />
      <q-banner v-if="actionError" class="error-banner q-mb-md" role="alert">{{ actionError }}</q-banner>
      <q-card v-if="!data.current" id="all-described" flat bordered>
        <q-card-section>
          <h2 class="text-h6">Wszystkie znaczniki są opisane</h2>
          <p class="muted">
            Nie ma nieopisanych znaczników {{ data.scope ? `w nagraniu „${data.scope.label}”` : 'w tym meczu' }}.
            Nowe pojawią się, gdy zaznaczysz kolejne momenty w odtwarzaczu albo wkleisz notatki.
          </p>
          <div class="describe-actions">
            <q-btn color="primary" label="Klipy meczu" :to="{ name: 'match-detail', params: { id: data.match.id } }" />
            <q-btn v-for="player in data.players" :key="player.value" outline :label="`Odtwarzacz: ${player.label}`" :to="{ name: 'recording', params: { id: player.value } }" />
          </div>
        </q-card-section>
      </q-card>
      <div v-else class="describe-layout">
        <q-card flat bordered>
          <q-card-section>
            <h2 class="text-h6">{{ data.current.time }} <span v-if="data.current.video" class="muted">({{ data.current.video }})</span></h2>
            <p class="muted" id="describe-position">
              <template v-if="data.position">Znacznik {{ data.position }} z {{ data.length }}</template>
              <template v-else>Ten klip jest już opisany. Zmiany zapiszesz jak edycję opisu.</template>
            </p>
            <p v-if="data.current.period" class="muted">{{ data.current.period }}</p>
            <q-banner v-if="data.current.problem" class="error-banner q-mb-md" role="alert">
              {{ data.current.problem.message }}
              <template v-if="data.current.problem.can_recut" #action>
                <q-btn flat label="Wytnij ponownie" :loading="working" @click="clipAction('recut')" />
              </template>
            </q-banner>
            <MediaPlayer v-if="data.current.preview.src" ref="player" :key="`${data.current.id}-${data.current.preview.src}`"
              :src="data.current.preview.src" :start="data.current.preview.start" label="Podgląd klipu do opisania"
              @time="pauseAtEnd" />
            <q-banner v-else-if="!data.current.problem" class="q-mb-md">Podgląd nie jest dostępny.</q-banner>
            <p v-if="data.current.preview.kind === 'draft'" class="muted q-mt-sm">Klip czeka na wycięcie. To podgląd z wersji roboczej; odtwarzanie zatrzyma się na końcu klipu.</p>
            <div class="describe-actions q-mt-sm">
              <q-btn v-if="data.current.preview.src" outline label="Odtwórz / pauza" no-caps @click="togglePlay"><kbd class="q-ml-sm">Spacja</kbd></q-btn>
              <q-btn v-if="data.current.preview.start !== undefined" flat label="Przewiń do początku klipu" @click="seekStart" />
            </div>
            <p v-if="data.current.proposal" class="muted q-mt-sm">{{ data.current.proposal }}</p>
          </q-card-section>
          <q-card-section>
            <ClipDescriptionForm v-if="data.can_edit" ref="form" :key="data.current.id" :id="data.current.id" :editor="data.current.editor" shortcuts @saved="next" />
            <div class="describe-actions q-mt-sm">
              <q-btn v-if="data.next_id && data.next_id !== data.current.id" flat label="Pomiń i przejdź dalej" @click="next" />
              <q-btn v-if="data.current.can_delete" flat color="negative" label="Usuń znacznik" :disable="working" @click="confirmDelete = true" />
              <q-btn flat label="Strona klipu" :to="{ name: 'clip-detail', params: { id: data.current.id } }" />
              <q-btn flat label="Odtwarzacz" :to="{ name: 'recording', params: { id: data.current.video_id } }" />
            </div>
            <p class="muted shortcuts" aria-label="Skróty klawiszowe">
              <span><kbd>1</kbd> CC</span> <span><kbd>2</kbd> U1</span> <span><kbd>3</kbd> U2</span> <span><kbd>0</kbd> cały zespół</span>
              <span><kbd>K</kbd> kategoria</span> <span><kbd>D</kbd> opis</span> <span><kbd>Spacja</kbd> odtwórz/pauza</span>
              <span><kbd>R</kbd> od początku</span> <span><kbd>Enter</kbd> zapisz i dalej</span> <span><kbd>Ctrl</kbd>+<kbd>Enter</kbd> zapisz w opisie</span><br>
              Skróty nie działają w polach tekstowych.
            </p>
          </q-card-section>
        </q-card>
        <q-card flat bordered>
          <q-card-section>
            <h3 class="text-subtitle1">Nieopisane znaczniki ({{ data.queue.length }})</h3>
            <ul class="describe-list" aria-label="Nieopisane znaczniki">
              <li v-for="item in data.queue" :key="item.id" :class="{ current: item.id === data.current.id }" :aria-current="item.id === data.current.id ? 'true' : undefined">
                <router-link :to="{ query: { ...route.query, clip: String(item.id) } }" class="info-time">{{ item.time }}</router-link>
                <span :class="{ muted: item.blocked }" :title="item.blocked ? 'Najpierw ustaw początki kwart' : undefined">{{ item.period }}</span>
                <span v-if="item.video" class="muted">{{ item.video }}</span>
                <span class="muted">{{ item.author ?? 'brak' }}</span>
                <q-badge class="state-badge" :data-status="item.status" :label="item.status_label" />
                <q-badge v-if="item.proposal" outline label="propozycja" title="Sędzia lub kategoria z notatek" />
              </li>
              <li v-if="data.position === null" class="muted">Ten klip nie jest na liście (już opisany).</li>
            </ul>
          </q-card-section>
        </q-card>
      </div>
    </template>
    <ConfirmAction v-model="confirmDelete" title="Usunąć znacznik?" message="Usunąć ten znacznik razem z klipem?" label="Usuń znacznik" :busy="working" @confirm="clipAction('delete')" />
  </q-page>
</template>

<style scoped>
h2 { overflow-wrap: break-word; min-width: 0; text-wrap: balance; }
.describe-layout { display: grid; gap: 16px; align-items: start; }
.describe-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.describe-list { margin: 0; padding: 0; list-style: none; }
.describe-list li { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--surface-separator); }
.describe-list li.current { font-weight: 600; background: var(--surface-accent); }
.shortcuts { margin-top: 16px; font-size: 0.85rem; line-height: 1.9; }
.shortcuts span { white-space: nowrap; margin-right: 8px; }
kbd { padding: 1px 6px; border: 1px solid var(--surface-border); border-radius: var(--radius-small); background: var(--surface); font: inherit; font-size: 0.85em; }
@media (min-width: 1000px) { .describe-layout { grid-template-columns: minmax(0, 2fr) minmax(280px, 1fr); } }
</style>
