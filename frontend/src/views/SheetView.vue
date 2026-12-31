<script setup lang="ts">
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ConfirmAction from '../components/common/ConfirmAction.vue'
import { confirmDialog } from '../composables/useConfirmDialog'
import { useDirtyGuard } from '../composables/useDirtyGuard'
import { useResource } from '../composables/useResource'
import type { Sheet } from '../types/assessments'
import MetaRow from '../components/common/MetaRow.vue'
import { metaParts, plainMeta } from '../utils/meta'

const route = useRoute()
const router = useRouter()
const editing = computed(() => route.params.mode === 'edit')
const base = computed(() => `/sheets/${route.params.id}`)
const { data, error, loading, saving, refresh, save } = useResource<Sheet>(() => base.value + (editing.value ? '/edit' : ''))
const values = ref<Record<string, string>>({})
const confirmation = ref(false)
const notice = ref('')
const { markClean } = useDirtyGuard(() => values.value)
watch(data, sheet => {
  if (!sheet) return
  values.value = { ...sheet.values }
  markClean()
  if (editing.value && !sheet.can_edit) void router.replace({ name: 'sheet', params: { id: sheet.id, mode: '' } })
})

function emptyFields(sheet: Sheet) {
  const keys = [...sheet.columns.flatMap(column => [...column.fields.map(field => field.key), column.overall, column.recommendation]), 'crew_note']
  return { empty: keys.filter(key => !values.value[key]?.trim()).length, total: keys.length }
}

async function publish() {
  if (!data.value) return
  if (values.value.difficulty) {
    const { empty, total } = emptyFields(data.value)
    const confirmed = await confirmDialog({
      title: 'Opublikować arkusz?',
      message: `Puste pola: ${empty} z ${total}. Opublikowany arkusz zobaczą sędziowie z obsady, szkoleniowcy i administratorzy.`,
      ok: 'Opublikuj',
    })
    if (!confirmed) return
  }
  await persist('publish')
}

async function persist(action: 'save' | 'publish' | 'refresh') {
  notice.value = ''
  const result = await save<{ id: number; editing: boolean; notes: string[] }>(`${base.value}/edit`, { ...values.value, action })
  if (!result) return
  markClean()
  if (result.editing) {
    notice.value = result.notes.join(' ') || 'Zapisano szkic.'
    refresh()
  } else {
    await router.replace({ name: 'sheet', params: { id: result.id, mode: '' } })
    notice.value = action === 'publish' ? 'Opublikowano arkusz.' : 'Zapisano arkusz.'
  }
}

function print() { window.print() }

async function remove() {
  const result = await save<{ match_id: number }>(`${base.value}/delete`)
  confirmation.value = false
  if (result) await router.replace({ name: 'match-detail', params: { id: result.match_id }, hash: '#arkusz' })
}
</script>

<template>
  <q-page class="matches-page document-page">
    <q-btn flat class="print-hide" label="Wróć do meczu" :to="data ? { name: 'match-detail', params: { id: data.match.id }, hash: '#arkusz' } : { name: 'matches' }" />
    <header class="page-heading"><div><h1>Arkusz oceny sędziów</h1><p v-if="data" class="muted meta-row"><MetaRow :items="metaParts(data.match.title)" /><span>{{ data.author }}</span><span>{{ data.published ? 'Opublikowany' : 'Szkic' }}</span></p></div></header>
    <LoadingSkeleton v-if="loading && !data" variant="detail" label="Ładowanie arkusza oceny" />
    <q-banner v-if="error" v-reveal="error" class="error-banner q-my-md print-hide" role="alert">{{ error }}</q-banner>
    <q-banner v-if="notice" v-reveal="notice" class="notice-success q-my-md print-hide" role="status">{{ notice }}</q-banner>
    <template v-if="data">
      <div class="row q-gutter-sm q-mb-md print-hide">
        <q-btn v-if="editing" flat label="Podgląd" :to="{ name: 'sheet', params: { id: data.id, mode: '' } }" />
        <q-btn v-else-if="data.can_edit" color="primary" label="Edytuj arkusz" :to="{ name: 'sheet', params: { id: data.id, mode: 'edit' } }" />
        <q-btn v-if="!editing" flat label="Drukuj / zapisz jako PDF" @click="print" />
        <q-btn v-if="data.can_delete" flat color="negative" label="Usuń arkusz" @click="confirmation = true" />
      </div>
      <q-form class="sheet-form" @submit="persist('save')">
        <q-card flat bordered>
          <q-card-section v-if="editing" class="sheet-summary">
            <q-input v-model="values.result" outlined label="Wynik" />
            <q-select v-model="values.difficulty" :options="data.difficulties" emit-value map-options outlined label="Stopień trudności" />
          </q-card-section>
          <q-card-section v-else>
            <dl class="sheet-summary">
              <div><dt>Wynik</dt><dd :class="{ muted: !values.result }">{{ values.result || 'brak' }}</dd></div>
              <div><dt>Stopień trudności</dt><dd :class="{ muted: !values.difficulty }">{{ data.difficulties.find(item => item.value === values.difficulty)?.label ?? 'brak' }}</dd></div>
            </dl>
          </q-card-section>
        </q-card>
        <q-banner v-if="editing && data.changes.length" class="notice-warning">
          Obsada meczu się zmieniła. {{ data.changes.map(change => plainMeta(change, ' ')).join('; ') }}
          <template #action><q-btn flat label="Zapisz i odśwież obsadę" :disable="saving" @click="persist('refresh')" /></template>
        </q-banner>
        <div class="sheet-columns">
          <q-card v-for="column in data.columns" :key="column.id" flat bordered>
            <q-card-section>
              <h2 class="text-h6"><MetaRow :items="metaParts(column.label)" /></h2>
              <div v-if="editing" class="sheet-form">
                <q-input v-for="field in column.fields" :key="field.key" v-model="values[field.key]" outlined type="textarea" autogrow :label="field.label" />
                <q-input v-model="values[column.overall]" outlined type="textarea" autogrow label="Ocena ogólna" />
                <q-input v-model="values[column.recommendation]" outlined type="textarea" autogrow label="Rekomendacja obsadowa" />
              </div>
              <dl v-else class="sheet-entries">
                <div v-for="field in column.fields" :key="field.key"><dt>{{ field.label }}</dt><dd :class="{ muted: !values[field.key] }">{{ values[field.key] || 'brak' }}</dd></div>
                <div><dt>Ocena ogólna</dt><dd :class="{ muted: !values[column.overall] }">{{ values[column.overall] || 'brak' }}</dd></div>
                <div><dt>Rekomendacja obsadowa</dt><dd :class="{ muted: !values[column.recommendation] }">{{ values[column.recommendation] || 'brak' }}</dd></div>
              </dl>
            </q-card-section>
          </q-card>
        </div>
        <q-input v-if="editing" v-model="values.crew_note" outlined type="textarea" autogrow label="Uwaga o obsadzie sędziowskiej" />
        <q-card v-else-if="values.crew_note" flat bordered>
          <q-card-section>
            <h2 class="text-h6">Uwaga o obsadzie sędziowskiej</h2>
            <p class="sheet-note">{{ values.crew_note }}</p>
          </q-card-section>
        </q-card>
        <div v-if="editing" class="row q-gutter-sm">
          <q-btn color="primary" type="submit" :label="data.published ? 'Zapisz zmiany' : 'Zapisz szkic'" :loading="saving" />
          <q-btn v-if="!data.published && data.can_publish" outline color="primary" label="Opublikuj" :disable="saving" @click="publish" />
        </div>
      </q-form>
      <ConfirmAction v-model="confirmation" title="Usunąć arkusz oceny?" :message="plainMeta(data.match.title)" label="Usuń arkusz" :busy="saving" @confirm="remove" />
    </template>
  </q-page>
</template>

<style scoped>
.sheet-form, .sheet-columns, .sheet-summary {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.sheet-summary { grid-template-columns: repeat(auto-fit, minmax(min(100%, 190px), 1fr)); }
.sheet-columns { grid-template-columns: repeat(auto-fit, minmax(min(100%, 280px), 1fr)); }
dl, dd, .sheet-note { margin: 0; }
dt { font-weight: 650; }
dd { color: var(--text-body); }
dd.muted { color: var(--text-muted); }
.sheet-entries > div + div { border-top: 1px solid var(--surface-border); margin-top: 8px; padding-top: 8px; }
dd, .sheet-note { white-space: pre-wrap; }
</style>
