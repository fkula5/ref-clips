<script setup lang="ts">
import LoadingSkeleton from '../common/LoadingSkeleton.vue'
import ResponsiveFilters from '../common/ResponsiveFilters.vue'
import { computed, reactive, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useResource } from '../../composables/useResource'
import type { SelectOption } from '../../types/api'

interface Entry {
  id: number; time: string; user: string; user_deleted: boolean; label: string; action: string
  target: string; status: number; ip: string
}
interface AuditData {
  items: Entry[]; page: number; pages: number; total: number; keep_days: number; notes: string[]
  filters: { user: string; action: string; errors: boolean; period: string; date_from: string; date_to: string }
  users: SelectOption[]; actions: SelectOption[]; periods: SelectOption[]
}

const names = ['user', 'action', 'errors', 'period', 'date_from', 'date_to', 'page'] as const
const route = useRoute()
const router = useRouter()
const query = computed(() => {
  const params = new URLSearchParams()
  for (const name of names) {
    const value = route.query[name]
    if (typeof value === 'string' && value) params.set(name, value)
  }
  return params.toString()
})
const { data, loading, error, refresh } = useResource<AuditData>(() => `/admin/audit?${query.value}`)
const form = reactive({ user: '', action: '', errors: false, period: '', date_from: '', date_to: '' })
const periods = computed(() => [{ value: '', label: 'Zakres dat poniżej' }, ...(data.value?.periods ?? [])])

watch(data, value => { if (value) Object.assign(form, value.filters) }, { immediate: true })

function apply() {
  const next: Record<string, string> = {}
  if (form.user) next.user = form.user
  if (form.action) next.action = form.action
  if (form.errors) next.errors = '1'
  if (form.period) next.period = form.period
  if (form.date_from) next.date_from = form.date_from
  if (form.date_to) next.date_to = form.date_to
  const target = { name: 'administration', params: { section: 'audit' }, query: next }
  if (router.resolve(target).fullPath === route.fullPath) refresh()
  else void router.push(target)
}

function changePage(page: number) {
  return router.push({ query: { ...route.query, page: page > 1 ? String(page) : undefined } })
}
</script>

<template>
  <section>
    <h2 class="text-h5 q-mb-sm">Dziennik aktywności</h2>
    <p class="muted">Operacje użytkowników (dodawanie, zmiany, usuwanie, logowanie, wgrywanie i pobieranie plików), od najnowszych.
      Treści komentarzy, hasła, tokeny i kody linków nie są zapisywane.<template v-if="data"> Wpisy są przechowywane {{ data.keep_days }} dni.</template></p>
    <ResponsiveFilters v-slot="{ close }" class="audit-filters q-mb-md">
      <q-form class="q-pa-sm" @submit="apply(); close()">
        <div class="filter-grid">
          <q-select v-model="form.user" :options="[{ value: '', label: 'Wszyscy' }, ...(data?.users ?? [])]" emit-value map-options outlined dense label="Użytkownik" />
          <q-select v-model="form.action" :options="[{ value: '', label: 'Wszystkie' }, ...(data?.actions ?? [])]" emit-value map-options outlined dense label="Operacja" />
          <q-select v-model="form.period" :options="periods" emit-value map-options outlined dense label="Okres" />
          <q-input v-model="form.date_from" type="date" label="Od" stack-label outlined dense :disable="Boolean(form.period)" />
          <q-input v-model="form.date_to" type="date" label="Do" stack-label outlined dense :disable="Boolean(form.period)" />
        </div>
        <div class="filter-actions">
          <q-checkbox v-model="form.errors" label="Tylko błędy (kod 400 i wyższy)" color="primary" />
          <q-btn type="submit" color="primary" label="Filtruj" :loading="loading" />
          <q-btn flat label="Wyczyść" :to="{ name: 'administration', params: { section: 'audit' } }" @click="close()" />
        </div>
      </q-form>
    </ResponsiveFilters>
    <LoadingSkeleton v-if="loading && !data" variant="list" label="Ładowanie dziennika aktywności" />
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">
      {{ error }}
      <template #action><q-btn flat label="Ponów" @click="refresh" /></template>
    </q-banner>
    <template v-if="data">
      <q-banner v-for="note in data.notes" :key="note" class="notice-warning q-mb-md" role="status">{{ note }}</q-banner>
      <p v-if="!data.items.length" class="muted">Brak wpisów dla tych filtrów.</p>
      <template v-else>
        <p class="info-context" aria-live="polite">Liczba wpisów: {{ data.total }}</p>
        <q-list bordered separator class="surface-panel rounded-borders" :aria-busy="loading" aria-label="Wpisy dziennika">
          <q-item v-for="entry in data.items" :key="entry.id" class="audit-entry" :data-action="entry.action">
            <q-item-section>
              <q-item-label class="audit-title">
                <strong>{{ entry.label }}</strong>
                <q-badge class="state-badge" :data-status="entry.status >= 400 ? 'error' : 'ready'" :label="`Kod ${entry.status}`" />
              </q-item-label>
              <q-item-label caption>{{ entry.time }}</q-item-label>
              <q-item-label caption>
                Kto: <template v-if="entry.user">{{ entry.user }}<template v-if="entry.user_deleted"> (konto usunięte)</template></template><template v-else>niezalogowany</template>
              </q-item-label>
              <q-item-label v-if="entry.target" caption>Obiekt: {{ entry.target }}</q-item-label>
              <q-item-label v-if="entry.ip" caption>Adres IP: {{ entry.ip }}</q-item-label>
            </q-item-section>
          </q-item>
        </q-list>
        <q-pagination v-if="data.pages > 1" class="q-mt-lg" :model-value="data.page" :max="data.pages" :max-pages="5" :disable="loading" boundary-numbers @update:model-value="changePage" />
      </template>
    </template>
  </section>
</template>

<style scoped>
.audit-filters { border: 1px solid var(--surface-border); background: var(--surface); border-radius: var(--radius-surface); padding: 6px; }
.audit-title { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; }
.audit-entry { padding-block: 12px; }
</style>
