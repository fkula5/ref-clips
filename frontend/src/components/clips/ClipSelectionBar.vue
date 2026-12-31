<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../api/client'
import type { ClipSelection } from '../../composables/useClipSelection'
import { useSession } from '../../composables/useSession'
import { dayOption } from '../../utils/plural'

const props = defineProps<{ selection: ClipSelection; days: number[]; limit: number; canExport?: boolean }>()
const session = useSession()
const chosenDays = ref<number>()
const sharing = ref(false)
const error = ref('')
const link = ref('')
const shareDays = computed({
  get: () => chosenDays.value ?? props.days[0],
  set: value => { chosenDays.value = value },
})
const tooMany = computed(() => props.selection.count.value > props.limit)
const canShare = computed(() => props.selection.count.value > 0 && !tooMany.value && props.selection.allShareable.value)
const exportLink = computed(() => {
  const params = new URLSearchParams()
  props.selection.exportableIds.value.forEach(id => params.append('ids', String(id)))
  return params.size ? `/clips/export.zip?${params}` : ''
})

async function createShare() {
  if (!canShare.value || !shareDays.value || sharing.value) return
  sharing.value = true
  error.value = ''
  link.value = ''
  try {
    const fields = new URLSearchParams({ days: String(shareDays.value) })
    props.selection.ids.value.forEach(id => fields.append('clip_ids', String(id)))
    const result = await session.submit<{ url: string }>('/share-links', fields)
    link.value = result.url
    props.selection.clear()
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    sharing.value = false
  }
}
</script>

<template>
  <q-card v-if="selection.count.value || link" flat bordered class="q-mb-md selection-bar">
    <q-card-section>
      <div v-if="selection.count.value" class="row items-center q-gutter-sm">
        <span class="selection-count" role="status">Zaznaczone: {{ selection.count.value }}</span>
        <span v-if="tooMany" class="text-negative">najwyżej {{ limit }} w jednym linku</span>
        <q-select v-if="canShare" v-model="shareDays" :options="days.map(dayOption)" emit-value map-options dense outlined label="Ważny przez" class="share-days" />
        <q-btn v-if="canShare" color="primary" label="Udostępnij wybrane" :loading="sharing" @click="createShare" />
        <q-btn v-if="canExport && exportLink" outline label="Pobierz wybrane jako ZIP" :href="exportLink" />
        <q-btn flat label="Wyczyść zaznaczenie" @click="selection.clear()" />
      </div>
      <p v-if="selection.count.value && !selection.allShareable.value" class="muted q-mt-sm q-mb-none">
        Część zaznaczonych klipów nie może być udostępniona linkiem.
      </p>
      <q-banner v-if="error" class="error-banner q-mt-sm" role="alert">{{ error }}</q-banner>
      <q-input v-if="link" :model-value="link" readonly outlined label="Skopiuj link" class="q-mt-md" />
    </q-card-section>
  </q-card>
</template>
