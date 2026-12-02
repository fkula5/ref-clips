<script setup lang="ts">
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { errorMessage } from '../api/client'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'

const router = useRouter()
const { submit } = useSession()
const { data, loading, error } = useResource<{ can_create: boolean }>(() => '/self-assessments/new')
const busy = ref(false)
const failure = ref('')

async function create() {
  if (busy.value) return
  busy.value = true
  failure.value = ''
  try {
    const result = await submit<{ id: number }>('/self-assessments/new')
    await router.replace({ name: 'self-assessment', params: { id: result.id, mode: 'edit' } })
  } catch (err) {
    failure.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <q-page class="matches-page document-page">
    <q-btn flat dense color="primary" icon="arrow_back" label="Samooceny" :to="{ name: 'self-assessments' }" class="q-mb-lg" />
    <header class="page-heading"><h1>Nowa samoocena — mecz spoza systemu</h1></header>
    <LoadingSkeleton v-if="loading && !data" variant="form" label="Sprawdzanie uprawnień" />
    <q-banner v-if="error" class="error-banner q-mb-md" role="alert">{{ error }}</q-banner>
    <q-card v-if="data" flat bordered>
      <q-card-section>
        <p>Dla meczu, którego nie ma w systemie: nagłówek (liga, data, drużyny, sędziowie) oraz nazwę i opis każdego klipu wpisujesz sam(a).
          Samoocena zostanie założona jako szkic, widoczny tylko dla Ciebie, dopóki jej nie wyślesz.</p>
        <q-banner v-if="failure" class="error-banner q-mb-md" role="alert">{{ failure }}</q-banner>
        <div class="row q-gutter-sm">
          <q-btn color="primary" label="Załóż samoocenę" :loading="busy" @click="create" />
          <q-btn flat label="Anuluj" :disable="busy" :to="{ name: 'self-assessments' }" />
        </div>
      </q-card-section>
    </q-card>
  </q-page>
</template>
