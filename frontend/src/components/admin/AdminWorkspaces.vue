<script setup lang="ts">
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useResource } from '../../composables/useResource'
import { useSession } from '../../composables/useSession'
import LoadingSkeleton from '../common/LoadingSkeleton.vue'
import MetaRow from '../common/MetaRow.vue'

interface Row { id: number; name: string; coordinator: string | null; members: number; archived: boolean }
const router = useRouter()
const session = useSession()
const { data, error, loading, saving, save } = useResource<{ items: Row[]; name_max: number }>(() => '/admin/workspaces')
const name = ref('')

async function create() {
  const result = await save<{ id: number }>('/admin/workspaces', { name: name.value })
  if (!result) return
  await session.refresh()
  await router.push({ name: 'workspace', params: { id: result.id } })
}
</script>

<template>
  <section>
    <h2 class="text-h5 q-mb-md">Organizacje</h2>
    <LoadingSkeleton v-if="loading && !data" variant="form" label="Ładowanie organizacji" />
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">{{ error }}</q-banner>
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
      <q-list bordered separator class="surface-panel rounded-borders">
        <q-item v-for="row in data.items" :key="row.id">
          <q-item-section>
            <q-item-label class="text-weight-medium row items-center q-gutter-x-sm">
              <span>{{ row.name }}</span>
              <q-badge v-if="row.archived" class="state-badge" data-status="queued" label="zarchiwizowana" />
            </q-item-label>
            <q-item-label caption><MetaRow :items="[row.coordinator ? `Koordynator: ${row.coordinator}` : 'Brak koordynatora', `Liczba osób: ${row.members}`]" /></q-item-label>
            <div class="q-mt-sm">
              <q-btn flat dense no-caps color="primary" label="Zarządzaj" :aria-label="`Zarządzaj: ${row.name}`" :to="{ name: 'workspace', params: { id: row.id } }" />
            </div>
          </q-item-section>
        </q-item>
      </q-list>
    </template>
  </section>
</template>
