<script setup lang="ts">
import { ref, watch } from 'vue'
import type { MatchDetail } from '../../types/api'
import ClipListSummary from '../clips/ClipListSummary.vue'
import TagPicker from '../clips/TagPicker.vue'

const props = defineProps<{ clips: MatchDetail['clips']; loading: boolean }>()
const emit = defineEmits<{ changePage: [page: number]; changeTags: [tags: string[]] }>()
const tagIds = ref([...props.clips.tag_ids])
watch(() => props.clips.tag_ids, ids => { tagIds.value = [...ids] })

function chooseTags(ids: string[]) {
  tagIds.value = ids
  emit('changeTags', ids)
}
</script>

<template>
  <section id="klipy" aria-labelledby="clips-title" :aria-busy="loading">
    <h2 id="clips-title" class="text-h6 q-mb-md">Klipy ({{ clips.total }})</h2>
    <TagPicker v-if="clips.tag_choices.length" :model-value="tagIds" :choices="clips.tag_choices" legend="Filtr tagów"
      hint="Pokazujemy klipy, które mają wszystkie zaznaczone tagi." class="q-mb-md" @update:model-value="chooseTags" />
    <p v-if="!clips.total" class="muted">{{ tagIds.length ? 'Żaden klip meczu nie ma wszystkich zaznaczonych tagów.' : 'Ten mecz nie ma jeszcze klipów.' }}</p>
    <q-list v-else bordered separator class="rounded-borders">
      <q-item v-for="clip in clips.items" :key="clip.id" clickable :to="{ name: 'clip-detail', params: { id: clip.id } }">
        <q-item-section>
          <ClipListSummary :time="clip.time" :description="clip.description" :tags="clip.tags"
            :title="clip.category || (clip.described ? 'Klip' : 'Znacznik do opisania')" />
        </q-item-section>
        <q-item-section side><q-badge class="state-badge" :data-status="clip.status_key" :label="clip.status" /></q-item-section>
      </q-item>
    </q-list>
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
