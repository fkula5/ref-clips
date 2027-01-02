<script setup lang="ts">
import HistoryNotice from '../components/common/HistoryNotice.vue'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { fetchCsrf } from '../api/auth'
import { errorMessage, request } from '../api/client'
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'

const route = useRoute()
const router = useRouter()
const session = useSession()
const path = computed(() => `/register/${encodeURIComponent(String(route.params.token))}`)
const { data, loading, error } = useResource<{ email: string; workspace: string; shares_history?: boolean }>(() => path.value)
const name = ref('')
const password = ref('')
const repeat = ref('')
const saving = ref(false)
const formError = ref('')

async function save() {
  if (saving.value) return
  saving.value = true
  formError.value = ''
  try {
    const { csrf_token } = await fetchCsrf()
    await request(path.value, {
      method: 'POST', headers: { 'X-CSRF-Token': csrf_token },
      body: new URLSearchParams({ name: name.value, password: password.value, password2: repeat.value }),
    })
    // Somebody else may be signed in on this browser: the new account has to sign in itself.
    await session.initialize()
    if (session.user.value) await session.logout()
    await router.replace({ name: 'login', query: { account: 'created' } })
  } catch (err) {
    formError.value = errorMessage(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <main class="login-form-wrap standalone-auth">
    <div class="login-form">
      <h1>Załóż konto</h1>
      <LoadingSkeleton v-if="loading && !data" variant="form" label="Sprawdzanie linku potwierdzającego" :rows="3" />
      <q-banner v-if="error || formError" class="error-banner q-my-md" role="alert">{{ error || formError }}</q-banner>
      <q-form v-if="data" @submit="save">
        <p class="register-facts">Adres {{ data.email }} jest potwierdzony. Po założeniu konta prośbę o dołączenie do organizacji <strong>{{ data.workspace }}</strong> zatwierdzi koordynator albo szkoleniowiec.</p>
        <HistoryNotice v-if="data.shares_history" audience="joining" />
        <q-input v-model="name" outlined label="Imię i nazwisko" autocomplete="name" maxlength="100" :rules="[v => Boolean(v?.trim()) || 'Podaj imię i nazwisko']" />
        <q-input v-model="password" outlined type="password" label="Hasło" autocomplete="new-password" hint="Co najmniej 10 znaków" :rules="[v => (v?.length ?? 0) >= 10 || 'Co najmniej 10 znaków']" />
        <q-input v-model="repeat" outlined type="password" label="Powtórz hasło" autocomplete="new-password" :rules="[v => v === password || 'Hasła nie są takie same']" />
        <q-btn type="submit" color="primary" unelevated no-caps size="lg" class="full-width" label="Załóż konto" :loading="saving" />
      </q-form>
    </div>
  </main>
</template>

<style scoped>
.standalone-auth { min-height: 100vh; min-height: 100dvh; }
.register-facts { overflow-wrap: anywhere; }
</style>
