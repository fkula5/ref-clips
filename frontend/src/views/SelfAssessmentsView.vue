<script setup lang="ts">
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useResource } from '../composables/useResource'
import type { AssessmentList } from '../types/assessments'

const route = useRoute()
const router = useRouter()
const { data, loading, error } = useResource<AssessmentList>(() => {
  const page = typeof route.query.page === 'string' ? route.query.page : '1'
  return `/self-assessments?${new URLSearchParams({ page })}`
})
const sections = computed(() => [
  { key: 'mine', label: 'Moje samooceny', items: data.value?.mine ?? [], show: true, withAuthor: false,
    empty: data.value?.form === false ? 'Nie masz tu żadnej samooceny.' : `Nie masz jeszcze samooceny. Zacznij ją na stronie meczu, w którym sędziowałeś(-aś)${data.value?.can_create ? ' albo utwórz samoocenę meczu spoza systemu' : ''}.` },
  { key: 'submitted', label: 'Wysłane samooceny', items: data.value?.submitted ?? [], show: Boolean(data.value?.staff), withAuthor: true,
    empty: 'Nikt jeszcze nie wysłał samooceny.' },
].filter(section => section.show))
</script>

<template>
  <q-page class="matches-page">
    <header class="page-heading">
      <h1>{{ data?.staff ? 'Samooceny sędziów' : 'Moje samooceny' }}</h1>
      <q-btn v-if="data?.can_create" color="primary" icon="add" label="Nowa samoocena: mecz spoza systemu" :to="{ name: 'self-assessment-new' }" />
    </header>
    <LoadingSkeleton v-if="loading && !data" variant="list" label="Ładowanie listy samoocen" />
    <q-banner v-if="error" class="error-banner q-my-md" role="alert">{{ error }}</q-banner>
    <template v-if="data">
      <p v-if="!data.form" class="muted">W tej organizacji arkusz samooceny jest wyłączony: samooceny można tylko przeglądać i pobierać.</p>
      <section v-for="section in sections" :key="section.key" class="q-mb-lg">
        <h2 class="text-h6">{{ section.label }}</h2>
        <p v-if="!section.items.length" class="muted">{{ section.empty }}</p>
        <q-list v-else bordered separator class="surface-panel rounded-borders" :aria-label="section.label">
          <q-item v-for="item in section.items" :key="item.id" clickable :to="{ name: 'self-assessment', params: { id: item.id, mode: item.published || section.key === 'submitted' ? '' : 'edit' } }">
            <q-item-section>
              <q-item-label><strong>{{ item.title }}</strong></q-item-label>
              <q-item-label caption class="meta-row">
                <q-badge v-if="item.standalone" class="state-badge" label="spoza systemu" />
                <span v-if="item.level">{{ item.level }}</span>
                <span v-if="section.withAuthor">{{ item.author }}</span>
                <span>{{ item.published ? 'wysłana' : 'zapisano' }} {{ item.date }}</span>
              </q-item-label>
            </q-item-section>
            <q-item-section side><q-badge class="state-badge" :data-status="item.published ? 'ready' : 'queued'" :label="item.published ? 'Wysłana' : 'Szkic'" /></q-item-section>
          </q-item>
        </q-list>
      </section>
      <q-pagination v-if="data.pages > 1" :model-value="data.page" :max="data.pages" boundary-numbers @update:model-value="page => router.replace({ query: { page: String(page) } })" />
    </template>
  </q-page>
</template>
