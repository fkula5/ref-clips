<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useResource } from '../../composables/useResource'
import { useSession } from '../../composables/useSession'
import LoadingSkeleton from '../common/LoadingSkeleton.vue'
import MetaRow from '../common/MetaRow.vue'

interface Row { id: number; name: string; coordinator: string | null; members: number; archived: boolean; self_assessment_form: boolean }
const router = useRouter()
const session = useSession()
const { data, error, loading, saving, refresh, save } = useResource<{ items: Row[]; name_max: number }>(() => '/admin/workspaces')
const name = ref('')
const notice = ref('')

async function create() {
  notice.value = ''
  const result = await save<{ id: number }>('/admin/workspaces', { name: name.value })
  if (!result) return
  await session.refresh()
  await router.push({ name: 'workspace', params: { id: result.id } })
}

async function setForm(row: Row, active: boolean) {
  notice.value = ''
  const result = await save<{ notice: string }>(`/workspaces/${row.id}/self-assessment-form`, { active: active ? '1' : '0' })
  if (!result) return
  notice.value = result.notice
  // The signed-in account's menu may follow.
  await session.refresh()
  refresh()
}
</script>

<template>
  <section>
    <h2 class="text-h5 q-mb-md">Organizacje</h2>
    <LoadingSkeleton v-if="loading && !data" variant="form" label="Ładowanie organizacji" />
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">{{ error }}</q-banner>
    <q-banner v-if="notice" class="notice-success q-my-md" role="status">{{ notice }}</q-banner>
    <template v-if="data">
      <q-card flat bordered class="q-mb-lg">
        <q-card-section>
          <h3 class="text-h6">Utwórz organizację</h3>
          <q-form class="q-gutter-sm" @submit="create">
            <q-input v-model="name" outlined label="Nazwa organizacji" :maxlength="data.name_max" :rules="[v => Boolean(v?.trim()) || 'Podaj nazwę organizacji.']" />
            <q-btn type="submit" color="primary" unelevated label="Utwórz" :loading="saving" />
          </q-form>
        </q-card-section>
      </q-card>
      <p class="muted">Po wyłączeniu arkusza samooceny istniejące samooceny zostają w organizacji, ale można je tylko przeglądać i pobierać.</p>
      <q-list bordered separator class="surface-panel rounded-borders">
        <q-item v-for="row in data.items" :key="row.id">
          <q-item-section>
            <q-item-label class="text-weight-medium row items-center q-gutter-x-sm">
              <span>{{ row.name }}</span>
              <q-badge v-if="row.archived" class="state-badge" data-status="queued" label="zarchiwizowana" />
            </q-item-label>
            <q-item-label caption><MetaRow :items="[row.coordinator ? `Koordynator: ${row.coordinator}` : 'Brak koordynatora', `Liczba osób: ${row.members}`]" /></q-item-label>
            <div class="q-mt-sm row items-center q-gutter-x-md">
              <q-btn flat dense no-caps color="primary" label="Zarządzaj" :aria-label="`Zarządzaj: ${row.name}`" :to="{ name: 'workspace', params: { id: row.id } }" />
              <q-toggle :model-value="row.self_assessment_form" label="Arkusz samooceny" :aria-label="`Arkusz samooceny: ${row.name}`" :disable="row.archived || saving" @update:model-value="value => setForm(row, value)" />
            </div>
          </q-item-section>
        </q-item>
      </q-list>
    </template>
  </section>
</template>
