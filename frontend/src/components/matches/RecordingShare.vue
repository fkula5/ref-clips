<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../api/client'
import { useSession } from '../../composables/useSession'
import type { RecordingSharing } from '../../types/api'
import ConfirmAction from '../common/ConfirmAction.vue'
import MetaRow from '../common/MetaRow.vue'

const props = defineProps<{ id: number; sharing: RecordingSharing }>()
const emit = defineEmits<{ saved: [] }>()
const { submit } = useSession()
const days = ref(props.sharing.default_days)
const url = ref('')
const created = ref('')
const copied = ref('')
const busy = ref(false)
const error = ref('')
const revokeId = ref<number | null>(null)
const confirmOpen = computed({
  get: () => revokeId.value !== null,
  set: open => { if (!open) revokeId.value = null },
})
const dayLabel = (value: number) => ({ value, label: `${value} ${value === 1 ? 'dzień' : 'dni'}` })

async function create() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  copied.value = ''
  try {
    const result = await submit<{ url: string }>(`/share-links/videos/${props.id}`, { days: String(days.value) })
    url.value = result.url
    created.value = `Link do nagrania jest gotowy. Skopiuj go teraz, bo po odświeżeniu strony nie da się go odczytać (możesz go wtedy unieważnić i utworzyć nowy).`
    emit('saved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function revoke() {
  const id = revokeId.value
  if (id === null || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await submit(`/share-links/${id}/revoke`)
    revokeId.value = null
    emit('saved')
  } catch (err) {
    error.value = errorMessage(err)
    revokeId.value = null
  } finally {
    busy.value = false
  }
}

async function copy() {
  try {
    await navigator.clipboard.writeText(url.value)
    copied.value = 'Link skopiowany.'
  } catch {
    copied.value = 'Nie udało się skopiować. Zaznacz link i skopiuj go ręcznie.'
  }
}
</script>

<template>
  <section class="recording-share" :aria-label="`Udostępnianie nagrania ${id}`">
    <q-form v-if="sharing.can_create" class="row items-center q-gutter-sm" @submit="create">
      <q-select v-model="days" :options="sharing.days.map(dayLabel)" emit-value map-options dense outlined label="Ważny przez" :disable="busy" class="share-days" />
      <q-btn type="submit" outline color="primary" label="Udostępnij nagranie" :loading="busy" />
    </q-form>
    <p v-if="sharing.can_create" class="muted share-note">Link do całego nagrania (wersja robocza 720p): odbiorca obejrzy je i pobierze bez logowania; zobaczy tylko wideo, nazwę meczu (datę i drużyny),
      ligę i termin ważności linku (bez nazwisk sędziów, opisów, komentarzy, ocen i klipów). Unieważnienie linku nie cofnie już pobranych plików.
      Na nagraniach mogą być niepełnoletni. Udostępniaj świadomie.
      <template v-if="sharing.expires">Link wygaśnie najpóźniej razem z nagraniem ({{ sharing.expires.slice(0, 10) }}).</template></p>
    <q-banner v-if="error" class="error-banner q-mb-sm" role="alert">{{ error }}</q-banner>
    <div v-if="url" class="share-created" role="status">
      <p class="q-mb-sm">{{ created }}</p>
      <q-input :model-value="url" readonly outlined label="Link do nagrania" @focus="($event.target as HTMLInputElement).select()">
        <template #append><q-btn flat dense icon="content_copy" aria-label="Kopiuj link" @click="copy" /></template>
      </q-input>
      <p v-if="copied" class="muted q-mt-xs q-mb-none">{{ copied }}</p>
    </div>
    <q-list v-if="sharing.links.length" separator class="q-mt-sm" aria-label="Aktywne linki do nagrania">
      <q-item v-for="link in sharing.links" :key="link.id">
        <q-item-section>
          <q-item-label>Ważny do {{ link.expiry }}</q-item-label>
          <q-item-label caption><MetaRow :items="[`Wejścia: ${link.views}`, link.creator && `utworzył(a): ${link.creator}`]" /></q-item-label>
        </q-item-section>
        <q-item-section v-if="link.can_revoke" side>
          <q-btn flat color="negative" label="Unieważnij" :aria-label="`Unieważnij link ważny do ${link.expiry}`" :disable="busy" @click="revokeId = link.id" />
        </q-item-section>
      </q-item>
    </q-list>
    <ConfirmAction v-model="confirmOpen" title="Unieważnić link?" message="Osoby, które mają link, stracą dostęp (pobrane pliki zostają)." label="Unieważnij" :busy="busy" @confirm="revoke" />
  </section>
</template>

<style scoped>
.recording-share { margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--surface-separator); }
.share-days { min-width: 150px; }
.share-note { font-size: 0.85rem; margin: 8px 0; }
</style>
