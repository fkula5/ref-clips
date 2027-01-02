<script setup lang="ts">
import SharedBadge from '../components/common/SharedBadge.vue'
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import ResponsiveFilters from '../components/common/ResponsiveFilters.vue'
import ClipListSummary from '../components/clips/ClipListSummary.vue'
import TagPicker from '../components/clips/TagPicker.vue'
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fetchLibrary } from '../api/clips'
import { errorMessage } from '../api/client'
import { useClipSelection } from '../composables/useClipSelection'
import { useSession } from '../composables/useSession'
import ClipSelectionBar from '../components/clips/ClipSelectionBar.vue'
import type { ClipLibrary } from '../types/api'

const labels = {
  match_id: 'Mecz',
  source: 'Źródło',
  person: 'Sędzia',
  category_id: 'Kategoria',
  period: 'Kwarta',
  described: 'Opis klipu',
  rating: 'Ocena',
  group: 'Grupa szkoleniowa',
}
const route = useRoute()
const router = useRouter()
const session = useSession()
const { user } = session
const filters = reactive<Record<string, string | null>>({})
const tagIds = ref<string[]>([])
const library = ref<ClipLibrary | null>(null)
const error = ref('')
const loading = ref(false)
const refresh = ref(0)
const selection = useClipSelection('library')
const filtered = computed(() => [...Object.keys(labels), 'since', 'tag', 'video_id']
  .some(key => [route.query[key]].flat().some(Boolean)))

watch([() => route.query, refresh], async ([query], _, onCleanup) => {
  if (route.name !== 'clips') return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const params = new URLSearchParams()
  for (const name of [...Object.keys(labels), 'since', 'page', 'video_id']) {
    const value = query[name]
    if (name !== 'page') filters[name] = typeof value === 'string' ? value : null
    if (typeof value === 'string' && value) params.set(name, value)
  }
  tagIds.value = [query.tag ?? []].flat().filter((value): value is string => typeof value === 'string' && Boolean(value))
  tagIds.value.forEach(id => params.append('tag', id))
  loading.value = true
  error.value = ''
  try {
    const result = await fetchLibrary(params, controller.signal)
    if (!controller.signal.aborted) {
      library.value = result
      selection.sync(result.items.map(item => ({ ...item, exportable: result.can_export && item.exportable })))
    }
  } catch (err) {
    if (controller.signal.aborted) return
    error.value = errorMessage(err)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })

function apply() {
  const query = { ...Object.fromEntries(Object.entries(filters).filter(([, value]) => value)), tag: tagIds.value }
  const target = { name: 'clips', query }
  if (router.resolve(target).fullPath === route.fullPath) refresh.value++
  else void router.push(target)
}

function changePage(page: number) {
  return router.push({ query: { ...route.query, page: page > 1 ? String(page) : undefined } })
}
</script>

<template>
  <q-page class="matches-page">
    <header class="page-heading">
      <h1>Klipy</h1>
      <q-btn v-if="user?.can_add_standalone_clip" outline color="primary" icon="add" label="Dodaj klip bez meczu" :to="{ name: 'standalone-new' }" />
    </header>
    <ResponsiveFilters v-slot="{ close }" class="clip-filters q-mb-md">
      <q-form class="q-pa-sm" @submit="apply(); close()">
        <div class="filter-grid">
          <q-select v-for="(label, name) in labels" :key="name" v-model="filters[name]" :options="library?.options[name] ?? []" :label="label" clearable outlined dense emit-value map-options />
          <q-input v-model="filters.since" type="date" label="Data meczu od" stack-label outlined dense />
        </div>
        <TagPicker v-if="library?.tags.length" v-model="tagIds" :choices="library.tags" legend="Tagi" hint="Klip ma wszystkie zaznaczone tagi." class="q-my-md" />
        <div class="filter-actions">
          <q-btn type="submit" color="primary" label="Filtruj" :loading="loading" />
          <q-btn flat label="Wyczyść" :to="{ name: 'clips' }" @click="close()" />
        </div>
      </q-form>
    </ResponsiveFilters>
    <ClipSelectionBar v-if="library" :selection="selection" :days="library.share_days" :limit="library.share_limit" :can-export="library.can_export" />
    <LoadingSkeleton v-if="loading" variant="list" label="Ładowanie biblioteki klipów" />
    <q-banner v-else-if="error" class="error-banner" role="alert">
      {{ error }}
      <template #action><q-btn flat label="Ponów" @click="refresh++" /></template>
    </q-banner>
    <template v-else-if="library">
      <p v-if="!library.total" class="muted">{{ filtered ? 'Brak klipów dla wybranych filtrów.' : 'Nie ma jeszcze klipów.' }}</p>
      <template v-else>
        <p class="info-context">Liczba wyników: {{ library.total }}</p>
        <q-list bordered separator class="surface-panel rounded-borders">
          <q-item v-for="clip in library.items" :key="clip.id" class="clip-result"
            :class="{ 'clip-selectable': clip.shareable || (library.can_export && clip.exportable) }">
            <q-item-section v-if="clip.shareable || (library.can_export && clip.exportable)" side class="clip-selection">
              <q-checkbox :model-value="selection.has(clip.id)" :aria-label="`Zaznacz klip ${clip.time}, ${clip.match.title}`"
                @update:model-value="selection.toggle({ ...clip, exportable: library.can_export && clip.exportable }, $event)" />
            </q-item-section>
            <q-item-section>
              <ClipListSummary
                :time="clip.time" :match="clip.standalone ? (clip.league ?? '') : clip.match.title" :standalone="clip.standalone"
                :official="clip.official" :description="clip.description" :tags="clip.tags"
                :title="clip.category || (clip.described ? 'Klip' : 'Znacznik do opisania')"
                :to="{ name: 'clip-detail', params: { id: clip.id }, query: route.query }" />
            </q-item-section>
            <q-item-section side class="clip-result-meta">
              <q-badge class="state-badge" :data-status="clip.status_key" :label="clip.status" />
              <SharedBadge v-if="clip.shared" class="q-mt-xs" />
              <span class="q-mt-xs text-caption info-context"><span class="meta-row"><span>Oceny {{ clip.ratings }}</span><span>Komentarze {{ clip.comments }}</span></span></span>
            </q-item-section>
          </q-item>
        </q-list>
        <q-pagination v-if="library.pages > 1" class="q-mt-lg" :model-value="library.page" :max="library.pages" :max-pages="5" :disable="loading" boundary-numbers @update:model-value="changePage" />
      </template>
    </template>
  </q-page>
</template>

<style scoped>
.clip-filters {
  border: 1px solid var(--surface-border);
  background: var(--surface);
  border-radius: var(--radius-surface);
  padding: 6px;
}
.clip-result { padding-block: 14px; }
.clip-result-meta { align-self: flex-start; }

@media (max-width: 599px) {
  .clip-result { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .clip-selectable { grid-template-columns: auto minmax(0, 1fr); }
  .clip-selection { grid-row: 1 / 3; align-self: start; padding: 0; }
  .clip-result-meta {
    grid-column: -2 / -1;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
    justify-content: flex-start;
    gap: 6px 8px;
    padding: 0;
  }
  .clip-result-meta .text-caption { margin: 0; }
}
</style>
