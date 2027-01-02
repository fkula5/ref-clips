<script setup lang="ts">
import SharedBadge from '../components/common/SharedBadge.vue'
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage } from '../api/client'
import { fetchMatchDetail } from '../api/matches'
import MatchClips from '../components/matches/MatchClips.vue'
import MatchRecordings from '../components/matches/MatchRecordings.vue'
import MatchUpload from '../components/matches/MatchUpload.vue'
import MatchDocuments from '../components/matches/MatchDocuments.vue'
import CommentsPanel from '../components/common/CommentsPanel.vue'
import ConfirmAction from '../components/common/ConfirmAction.vue'
import { useSession } from '../composables/useSession'
import type { MatchDetail } from '../types/api'

const route = useRoute()
const router = useRouter()
const session = useSession()
const match = ref<MatchDetail | null>(null)
const loading = ref(true)
const error = ref('')
const refresh = ref(0)
const confirmDelete = ref(false)
const deleting = ref(false)
const dateFormatter = new Intl.DateTimeFormat('pl-PL', { dateStyle: 'long' })
const deleteWarning = computed(() => 'Usunięcie meczu oraz jego nagrań, klipów i opinii jest trwałe.'
  + (match.value?.seen_elsewhere
    ? ' Ten mecz jest widoczny także w innej organizacji. Usunięcie obejmie również wszystko, co mogła przy nim dodać.'
    : ''))

async function deleteMatch() {
  const id = match.value?.id
  if (!id || deleting.value) return
  deleting.value = true
  error.value = ''
  try {
    await session.submit(`/matches/${id}/delete`)
    await router.replace({ name: 'matches' })
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    confirmDelete.value = false
    deleting.value = false
  }
}

const FILTERS = ['person', 'category_id', 'period', 'described', 'rating'] as const

const clipQuery = computed(() => {
  const params = new URLSearchParams({ page: typeof route.query.page === 'string' ? route.query.page : '1' })
  FILTERS.forEach(name => {
    const value = route.query[name]
    if (typeof value === 'string' && value) params.set(name, value)
  })
  ;[route.query.tag ?? []].flat().forEach(tag => { if (typeof tag === 'string' && tag) params.append('tag', tag) })
  return params.toString()
})

watch([() => route.params.id, clipQuery, refresh], async ([id, query], _, onCleanup) => {
  if (typeof id !== 'string') return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  if (String(match.value?.id) !== id) match.value = null
  loading.value = true
  error.value = ''
  try {
    const detail = await fetchMatchDetail(id, new URLSearchParams(query), controller.signal)
    if (!controller.signal.aborted) match.value = detail
  } catch (err) {
    if (controller.signal.aborted) return
    error.value = errorMessage(err)
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })

watch(() => match.value?.pending, (pending, _, onCleanup) => {
  if (!pending) return
  const timer = setInterval(() => {
    if (!document.hidden && !loading.value && !error.value && !deleting.value) refresh.value++
  }, 5000)
  onCleanup(() => clearInterval(timer))
})

function changePage(page: number) {
  return router.push({ query: { ...route.query, page: page > 1 ? String(page) : undefined } })
}

function changeFilters(filters: Record<string, string>, tags: string[]) {
  return router.push({ query: { ...route.query, ...Object.fromEntries(FILTERS.map(name => [name, filters[name]])), tag: tags, page: undefined } })
}
</script>

<template>
  <q-page class="matches-page">
    <q-btn flat dense color="primary" icon="arrow_back" label="Mecze" :to="{ name: 'matches' }" class="q-mb-lg" />
    <LoadingSkeleton v-if="loading && !match" variant="detail" label="Ładowanie szczegółów meczu" />
    <q-banner v-if="error" class="error-banner q-mb-md" role="alert">
      {{ error }}
      <template #action><q-btn flat label="Ponów" @click="refresh++" /></template>
    </q-banner>
    <template v-if="match">
      <header class="page-heading q-mt-md">
        <div>
          <p class="muted meta-row"><span>{{ dateFormatter.format(new Date(match.date + 'T12:00:00')) }}</span><span>{{ match.level || 'Bez ligi' }}</span></p>
          <h1>{{ match.teams }}</h1>
          <p class="muted q-mb-xs team-colors">
            <template v-for="(team, index) in match.teams_detail" :key="index">
              <span v-if="index" class="q-mx-xs">vs</span>
              <i class="team-swatch" :style="team.hex ? { background: team.hex } : undefined" aria-hidden="true" />
              {{ team.name || 'bez nazwy' }}<template v-if="team.color"> ({{ team.color }})</template>
            </template>
          </p>
          <p v-if="match.created_by" class="muted q-mb-xs">Dodał(a): {{ match.created_by }}, {{ match.created_on }}</p>
          <q-badge class="state-badge" :data-status="match.state.code" :label="match.state.label" />
          <SharedBadge v-if="match.shared" class="q-ml-sm" />
          <p v-if="match.state.detail" class="muted q-mt-sm">{{ match.state.detail }}</p>
          <p v-if="match.expiry" class="muted q-mt-sm">{{ match.expiry }}</p>
        </div>
        <div class="row q-gutter-sm">
          <q-btn v-if="match.can_edit" outline color="primary" label="Edytuj" :to="{ name: 'match-edit', params: { id: match.id } }" />
          <q-btn v-if="match.can_delete" flat color="negative" label="Usuń mecz" :disable="deleting" @click="confirmDelete = true" />
        </div>
      </header>
      <q-card flat bordered class="q-mb-lg">
        <q-card-section>
          <h2 class="text-h6 q-mb-sm">Obsada sędziowska</h2>
          <div v-if="match.officials.length" class="row q-gutter-sm">
            <q-chip v-for="official in match.officials" :key="official.function" class="crew-chip">
              <strong class="q-mr-sm">{{ official.function }}</strong>
              <RouterLink v-if="official.user_id && official.profile !== false" :to="{ name: 'referee', params: { id: official.user_id } }">{{ official.name }}</RouterLink>
              <span v-else>{{ official.name }}</span>
              <small v-if="official.user_id" class="q-ml-sm muted" title="Ma konto w aplikacji">konto</small>
              <small v-else class="q-ml-sm muted" title="Sędzia bez konta">bez konta</small>
              <small v-if="official.user_id === match.me" class="q-ml-sm text-primary">to Ty</small>
            </q-chip>
          </div>
          <p v-else class="muted q-mb-none">Nie podano obsady.</p>
        </q-card-section>
        <q-separator />
        <q-card-section>
          <MatchRecordings :key="match.id" :recordings="match.videos" @saved="refresh++" />
          <MatchUpload v-if="match.upload" :key="`upload-${match.id}`" :id="match.id" :settings="match.upload" @uploaded="refresh++" />
          <q-btn flat round icon="refresh" aria-label="Odśwież nagrania i klipy" class="q-mt-sm" :disable="loading" @click="refresh++" />
        </q-card-section>
        <q-separator />
        <q-card-section>
          <q-btn v-if="match.can_describe && match.clips.all_total" :outline="!match.clips.undescribed" :unelevated="Boolean(match.clips.undescribed)" color="primary" :label="`Opisz znaczniki (${match.clips.undescribed})`" :to="{ name: 'describe-queue', params: { id: match.id } }" />
          <q-btn v-if="match.clips.all_total" flat color="primary" label="Filtruj klipy meczu" :to="{ name: 'clips', query: { match_id: String(match.id) } }" />
          <MatchClips :match-id="match.id" :clips="match.clips" :loading="loading" @change-page="changePage" @change-filters="changeFilters" />
        </q-card-section>
      </q-card>
      <ConfirmAction v-model="confirmDelete" title="Usunąć mecz?" :message="deleteWarning" label="Usuń mecz" :busy="deleting" @confirm="deleteMatch" />
      <MatchDocuments :key="`documents-${match.id}`" :id="match.id" :documents="match.documents" @saved="refresh++" />
      <q-card flat bordered>
        <q-card-section><CommentsPanel :key="`comments-${match.id}`" :base="`/matches/${match.id}`" :can-add="match.can_comment" /></q-card-section>
      </q-card>
    </template>
  </q-page>
</template>

<style scoped>
.team-swatch {
  display: inline-block;
  width: 0.9em;
  height: 0.9em;
  margin-right: 4px;
  border: 1px solid var(--surface-border);
  border-radius: 50%;
  vertical-align: -1px;
}
</style>
