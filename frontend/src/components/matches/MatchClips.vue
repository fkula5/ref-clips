<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useClipSelection } from '../../composables/useClipSelection'
import type { MatchClipPage } from '../../types/api'
import ClipListSummary from '../clips/ClipListSummary.vue'
import ClipSelectionBar from '../clips/ClipSelectionBar.vue'
import TagPicker from '../clips/TagPicker.vue'
import ResponsiveFilters from '../common/ResponsiveFilters.vue'

const props = defineProps<{ matchId: number; clips: MatchClipPage; loading: boolean }>()
const emit = defineEmits<{ changePage: [page: number]; changeFilters: [filters: Record<string, string>, tags: string[]] }>()
const route = useRoute()
const labels = {
  person: 'Sędzia', category_id: 'Kategoria', period: 'Kwarta', described: 'Opis klipu', rating: 'Ocena',
} as const
const filters = reactive<Record<string, string | null>>({ ...props.clips.filters })
const tagIds = ref([...props.clips.tag_ids])
const selection = useClipSelection(`match-${props.matchId}`)
watch(() => props.clips.filters, values => Object.assign(filters, values))
watch(() => props.clips.tag_ids, ids => { tagIds.value = [...ids] })
watch(() => props.clips.items, items => selection.sync(items), { immediate: true })

function apply() {
  emit('changeFilters', Object.fromEntries(Object.entries(filters).filter(([, value]) => value)) as Record<string, string>, tagIds.value)
}

function chooseTags(ids: string[]) {
  tagIds.value = ids
  apply()
}
</script>

<template>
  <section id="klipy" aria-labelledby="clips-title" :aria-busy="loading">
    <h2 id="clips-title" class="text-h6 q-mt-md q-mb-md">Klipy ({{ clips.all_total }}{{ clips.undescribed ? `, nieopisane: ${clips.undescribed}` : '' }})</h2>
    <template v-if="clips.all_total">
      <ResponsiveFilters class="q-mb-md">
        <div class="filter-grid">
          <q-select v-for="(label, name) in labels" :key="name" v-model="filters[name]" :options="clips.options[name]" :label="label"
            clearable outlined dense emit-value map-options @update:model-value="apply" />
        </div>
      </ResponsiveFilters>
      <TagPicker v-if="clips.tag_choices.length" :model-value="tagIds" :choices="clips.tag_choices" legend="Filtr tagów"
        hint="Pokazujemy klipy, które mają wszystkie zaznaczone tagi." class="q-mb-md" @update:model-value="chooseTags" />
      <ClipSelectionBar :selection="selection" :days="clips.share_days" :limit="clips.share_limit" />
    </template>
    <p v-if="!clips.all_total" class="muted">Ten mecz nie ma jeszcze klipów. Klipy powstają ze znaczników zaznaczonych w odtwarzaczu albo z wklejonych notatek.</p>
    <p v-else-if="!clips.total" class="muted">Brak klipów dla wybranych filtrów.</p>
    <q-list v-else bordered separator class="rounded-borders">
      <q-item v-for="clip in clips.items" :key="clip.id">
        <q-item-section v-if="clip.shareable" side>
          <q-checkbox :model-value="selection.has(clip.id)" :aria-label="`Zaznacz klip ${clip.time}`"
            @update:model-value="selection.toggle(clip, $event)" />
        </q-item-section>
        <q-item-section>
          <ClipListSummary :time="clip.time" :description="clip.description" :tags="clip.tags"
            :title="clip.category || (clip.described ? 'Klip' : 'Znacznik do opisania')"
            :to="{ name: 'clip-detail', params: { id: clip.id }, query: route.query }" />
        </q-item-section>
        <q-item-section side><q-badge class="state-badge" :data-status="clip.status_key" :label="clip.status" /></q-item-section>
      </q-item>
    </q-list>
    <p v-if="clips.total && clips.total !== clips.all_total" class="muted q-mt-sm q-mb-none">Pokazano {{ clips.total }} z {{ clips.all_total }}.</p>
    <q-pagination
      v-if="clips.pages > 1"
      class="q-mt-md"
      :model-value="clips.page"
      :max="clips.pages"
      :max-pages="5"
      :disable="loading"
      boundary-numbers
      @update:model-value="$emit('changePage', $event)"
    />
  </section>
</template>

<style scoped>
h2 { overflow-wrap: break-word; min-width: 0; text-wrap: balance; }
</style>
