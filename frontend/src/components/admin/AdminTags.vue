<script setup lang="ts">
import LoadingSkeleton from '../common/LoadingSkeleton.vue'
import { ref } from 'vue'
import ConfirmAction from '../common/ConfirmAction.vue'
import { useResource } from '../../composables/useResource'

interface Tag { id: number; code: string; name: string; description: string; used: number; used_elsewhere: boolean }
interface TagData { items: Tag[]; limits: { code: number; name: number; description: number } }

const { data, error, loading, saving, refresh, save } = useResource<TagData>(() => '/admin/tags')
const editing = ref<Tag | null>(null)
const adding = ref(false)
const opened = ref(0)
const draft = ref({ code: '', name: '', description: '' })
const notice = ref('')
const deleting = ref<Tag | null>(null)
const confirmDelete = ref(false)

function edit(tag: Tag | null) {
  editing.value = tag
  opened.value++
  adding.value = !tag
  draft.value = { code: tag?.code ?? '', name: tag?.name ?? '', description: tag?.description ?? '' }
}

function close() {
  editing.value = null
  adding.value = false
}

async function change(path: string, fields: Record<string, string> = {}) {
  notice.value = ''
  const result = await save<{ notice: string }>(`/admin/tags${path}`, fields)
  if (!result) return false
  notice.value = result.notice
  refresh()
  return true
}

async function submit() {
  if (await change(editing.value ? `/${editing.value.id}/update` : '', draft.value)) close()
}

async function remove() {
  if (deleting.value && await change(`/${deleting.value.id}/delete`)) confirmDelete.value = false
}

function askDelete(tag: Tag) {
  deleting.value = tag
  confirmDelete.value = true
}
</script>

<template>
  <section>
    <header class="page-heading">
      <h2 class="text-h5">Tagi</h2>
      <q-btn color="primary" label="Dodaj tag" :disable="loading || !data" @click="edit(null)" />
    </header>
    <p class="muted">Krótkie oznaczenia klipów, np. DW (Double whistle) albo HD (Help defender). Tagi z listy przypisujesz do klipu przy opisie,
      po nich filtrujesz klipy, a ich skróty trafiają do nazw pobieranych plików MP4 (nie dotyczy linków publicznych).
      Zmiana skrótu lub nazwy obowiązuje od razu na wszystkich klipach, a usunięcie tagu zdejmuje go ze wszystkich klipów.</p>
    <LoadingSkeleton v-if="loading && !data" variant="list" label="Ładowanie tagów" />
    <q-banner v-if="notice" v-reveal="notice" class="notice-success q-my-md" role="status">{{ notice }}</q-banner>
    <q-banner v-if="error" v-reveal="error" class="error-banner q-my-md" role="alert">
      {{ error }}
      <template v-if="!data" #action><q-btn flat label="Ponów" @click="refresh" /></template>
    </q-banner>
    <q-card v-if="data && (editing || adding)" v-reveal="opened" flat bordered class="q-my-md">
      <q-card-section>
        <h3 class="text-h6 q-mb-sm">{{ editing ? `Edycja tagu ${editing.code}` : 'Nowy tag' }}</h3>
        <q-form class="q-gutter-sm" @submit="submit">
          <q-input v-model="draft.code" outlined label="Skrót" :maxlength="data.limits.code" autocapitalize="characters" autocomplete="off"
            hint="Litery bez polskich znaków, cyfry i myślnik; zapisujemy wielkimi literami." :rules="[v => Boolean(v?.trim()) || 'Podaj skrót tagu.']" />
          <q-input v-model="draft.name" outlined label="Pełna nazwa" :maxlength="data.limits.name" :rules="[v => Boolean(v?.trim()) || 'Podaj pełną nazwę tagu.']" />
          <q-input v-model="draft.description" outlined label="Opis (opcjonalnie)" :maxlength="data.limits.description" />
          <div class="row q-gutter-sm">
            <q-btn color="primary" type="submit" label="Zapisz" :loading="saving" />
            <q-btn flat label="Anuluj" :disable="saving" @click="close" />
          </div>
        </q-form>
      </q-card-section>
    </q-card>
    <template v-if="data">
      <p v-if="!data.items.length" class="muted">Brak tagów. Przy opisie klipu nie będzie z czego wybierać.</p>
      <q-list v-else bordered separator class="surface-panel rounded-borders">
        <q-item v-for="(tag, index) in data.items" :key="tag.id">
          <q-item-section>
            <q-item-label><span class="info-category">{{ tag.code }}</span> {{ tag.name }}</q-item-label>
            <q-item-label v-if="tag.description" caption>{{ tag.description }}</q-item-label>
            <q-item-label caption>Klipy: {{ tag.used }}</q-item-label>
            <div class="row q-gutter-xs">
              <q-btn flat dense label="Edytuj" :aria-label="`Edytuj tag ${tag.code}`" :disable="saving" @click="edit(tag)" />
              <q-btn flat dense icon="arrow_upward" :aria-label="`Przesuń wyżej: ${tag.code}`" :disable="index === 0 || saving || loading" @click="change(`/${tag.id}/move`, { direction: 'up' })" />
              <q-btn flat dense icon="arrow_downward" :aria-label="`Przesuń niżej: ${tag.code}`" :disable="index + 1 === data.items.length || saving || loading" @click="change(`/${tag.id}/move`, { direction: 'down' })" />
              <q-btn flat dense color="negative" label="Usuń" :aria-label="`Usuń tag ${tag.code}`" :disable="saving" @click="askDelete(tag)" />
            </div>
          </q-item-section>
        </q-item>
      </q-list>
    </template>
    <ConfirmAction v-if="deleting" v-model="confirmDelete" title="Usunąć tag?" label="Usuń tag" :busy="saving"
      :message="`${deleting.code} (${deleting.name}). ${deleting.used ? `Zostanie zdjęty z klipów: ${deleting.used}.` : 'Żaden klip go nie używa.'}${deleting.used_elsewhere ? ' Zostanie też zdjęty z klipów w innych organizacjach.' : ''}`"
      @confirm="remove" />
  </section>
</template>
