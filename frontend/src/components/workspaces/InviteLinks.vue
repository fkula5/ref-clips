<script setup lang="ts">
import { computed, ref } from 'vue'
import { errorMessage } from '../../api/client'
import { useSession } from '../../composables/useSession'
import ConfirmAction from '../common/ConfirmAction.vue'
import MetaRow from '../common/MetaRow.vue'

interface InviteLink { id: number; created: string; expires: string; creator: string | null }

const props = defineProps<{ workspaceId: number; links: InviteLink[]; days: number; canCreate: boolean }>()
const emit = defineEmits<{ saved: [] }>()
const { submit } = useSession()
const url = ref('')
const copied = ref('')
const busy = ref(false)
const error = ref('')
const revokeId = ref<number | null>(null)
const confirmOpen = computed({
  get: () => revokeId.value !== null,
  set: open => { if (!open) revokeId.value = null },
})

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await action()
    emit('saved')
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

function create() {
  return run(async () => {
    copied.value = ''
    url.value = (await submit<{ url: string }>(`/workspaces/${props.workspaceId}/invites`)).url
  })
}

async function revoke() {
  const id = revokeId.value
  if (id === null) return
  await run(async () => {
    await submit(`/workspaces/${props.workspaceId}/invites/${id}/revoke`)
    // The shown link may be the revoked one, and only its hash says which it was.
    url.value = ''
  })
  revokeId.value = null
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
  <section aria-label="Linki z zaproszeniem" class="q-mb-lg">
    <h2 class="text-h6">Linki z zaproszeniem</h2>
    <p v-if="canCreate" class="muted">Z jednego linku może skorzystać wiele osób przez {{ days }} dni. Każdą prośbę o dołączenie trzeba zatwierdzić.</p>
    <p v-else class="muted">Linki nie przyjmują nowych osób, dopóki organizacja jest zarchiwizowana.</p>
    <q-banner v-if="error" class="error-banner q-mb-sm" role="alert">{{ error }}</q-banner>
    <q-btn v-if="canCreate" outline color="primary" no-caps label="Utwórz link" :loading="busy" @click="create" />
    <div v-if="url" class="q-mt-md" role="status">
      <p class="q-mb-sm">Skopiuj link teraz, bo później nie da się go odczytać.</p>
      <q-input :model-value="url" readonly outlined label="Link z zaproszeniem" @focus="($event.target as HTMLInputElement).select()">
        <template #append><q-btn flat dense icon="content_copy" aria-label="Kopiuj link" @click="copy" /></template>
      </q-input>
      <p v-if="copied" class="muted q-mt-xs q-mb-none">{{ copied }}</p>
    </div>
    <q-list v-if="links.length" bordered separator class="surface-panel rounded-borders q-mt-md" aria-label="Aktywne linki">
      <q-item v-for="link in links" :key="link.id">
        <q-item-section>
          <q-item-label>Ważny do {{ link.expires }}</q-item-label>
          <q-item-label caption><MetaRow :items="[`utworzony ${link.created}`, link.creator && `utworzył(a): ${link.creator}`]" /></q-item-label>
        </q-item-section>
        <q-item-section side>
          <q-btn flat no-caps color="negative" label="Unieważnij" :aria-label="`Unieważnij link ważny do ${link.expires}`" :disable="busy" @click="revokeId = link.id" />
        </q-item-section>
      </q-item>
    </q-list>
    <ConfirmAction v-model="confirmOpen" title="Unieważnić link?" message="Nikt więcej z niego nie skorzysta, także osoby w trakcie zakładania konta. Wysłane już prośby zostają." label="Unieważnij" :busy="busy" @confirm="revoke" />
  </section>
</template>
