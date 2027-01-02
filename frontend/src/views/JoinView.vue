<script setup lang="ts">
import HistoryNotice from '../components/common/HistoryNotice.vue'
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { fetchCsrf } from '../api/auth'
import { errorMessage, request } from '../api/client'
import LoadingSkeleton from '../components/common/LoadingSkeleton.vue'
import { useResource } from '../composables/useResource'
import { useSession } from '../composables/useSession'

interface Invite { workspace: string; membership: 'pending' | 'active' | null; shares_history?: boolean }

const route = useRoute()
const session = useSession()
const { user } = session
const path = computed(() => `/join/${encodeURIComponent(String(route.params.token))}`)
const { data, loading, error, refresh } = useResource<Invite>(() => path.value)
const ready = ref(false)
const busy = ref('')
const formError = ref('')
const email = ref('')
const password = ref('')
const newEmail = ref('')
const contact = ref('')
const hours = ref<number>()

async function run(what: string, action: () => Promise<void>) {
  if (busy.value) return
  busy.value = what
  formError.value = ''
  try {
    await action()
  } catch (err) {
    formError.value = errorMessage(err)
  } finally {
    busy.value = ''
  }
}

const signIn = () => run('login', async () => {
  await session.login({ email: email.value, password: password.value })
  password.value = ''
  refresh()
})

const signOut = () => run('logout', async () => {
  await session.logout()
  refresh()
})

const join = () => run('join', async () => {
  await session.submit(path.value)
  await session.refresh()
  refresh()
})

const register = () => run('register', async () => {
  const { csrf_token } = await fetchCsrf()
  const result = await request<{ hours: number }>(`${path.value}/email`, {
    method: 'POST', headers: { 'X-CSRF-Token': csrf_token },
    body: new URLSearchParams({ email: newEmail.value, contact_url: contact.value }),
  })
  hours.value = result.hours
})

onMounted(() => run('session', async () => {
  await session.initialize()
  ready.value = true
}))
</script>

<template>
  <main class="login-form-wrap standalone-auth">
    <div class="login-form">
      <h1>Zaproszenie</h1>
      <LoadingSkeleton v-if="(loading && !data) || (!ready && !formError)" variant="form" label="Sprawdzanie linku z zaproszeniem" :rows="2" />
      <q-banner v-if="error || formError" class="error-banner q-my-md" role="alert">{{ error || formError }}</q-banner>
      <template v-if="data && ready">
        <p class="invite-workspace">Organizacja <strong>{{ data.workspace }}</strong></p>
        <HistoryNotice v-if="data.shares_history && data.membership !== 'active'" audience="joining" />
        <template v-if="user">
          <p class="muted">Zalogowano jako {{ user.name }} ({{ user.email }}).</p>
          <template v-if="data.membership === 'active'">
            <p role="status">Należysz już do tej organizacji.</p>
            <q-btn color="primary" unelevated no-caps label="Przejdź do aplikacji" :to="{ name: 'matches' }" />
          </template>
          <template v-else-if="data.membership === 'pending'">
            <p role="status">Prośba o dołączenie czeka na zatwierdzenie przez koordynatora albo szkoleniowca.</p>
            <q-btn color="primary" unelevated no-caps label="Przejdź do aplikacji" :to="{ name: 'matches' }" />
          </template>
          <template v-else>
            <p>Koordynator albo szkoleniowiec zobaczy Twoje imię, nazwisko i adres e-mail i zatwierdzi prośbę.</p>
            <q-btn color="primary" unelevated no-caps size="lg" class="full-width" label="Dołącz" :loading="busy === 'join'" @click="join" />
          </template>
          <q-btn flat no-caps color="primary" class="q-mt-md" label="Zaloguj się na inne konto" :loading="busy === 'logout'" @click="signOut" />
        </template>
        <template v-else>
          <section aria-labelledby="join-sign-in">
            <h2 id="join-sign-in" class="text-h6">Mam konto</h2>
            <q-form @submit="signIn">
              <q-input v-model="email" outlined type="email" label="Adres e-mail" autocomplete="username" :rules="[v => Boolean(v?.trim()) || 'Podaj adres e-mail']" />
              <q-input v-model="password" outlined type="password" label="Hasło" autocomplete="current-password" :rules="[v => Boolean(v) || 'Podaj hasło']" />
              <q-btn type="submit" color="primary" unelevated no-caps label="Zaloguj się" :loading="busy === 'login'" />
              <q-btn flat no-caps color="primary" label="Nie pamiętasz hasła?" :to="{ name: 'password-reset' }" />
            </q-form>
          </section>
          <q-separator class="q-my-lg" />
          <section aria-labelledby="join-register">
            <h2 id="join-register" class="text-h6">Nie mam konta</h2>
            <q-banner v-if="hours" class="notice-success" role="status">
              Wysłaliśmy wiadomość z dalszymi krokami. Link w niej jest ważny {{ hours }} godziny. Jeśli nic nie przyjdzie w kilka minut, sprawdź spam i spróbuj później.
            </q-banner>
            <q-form v-else @submit="register">
              <p class="muted">Podaj adres e-mail. Wyślemy na niego link, pod którym ustawisz imię, nazwisko i hasło.</p>
              <q-input v-model="newEmail" outlined type="email" label="E-mail nowego konta" autocomplete="email" maxlength="255" :rules="[v => Boolean(v?.trim()) || 'Podaj adres e-mail']" />
              <div class="join-trap" aria-hidden="true"><label>Nie wypełniaj <input v-model="contact" tabindex="-1" autocomplete="off"></label></div>
              <q-btn type="submit" outline color="primary" no-caps label="Wyślij link" :loading="busy === 'register'" />
            </q-form>
          </section>
        </template>
      </template>
    </div>
  </main>
</template>

<style scoped>
.standalone-auth { min-height: 100vh; min-height: 100dvh; }
.invite-workspace { font-size: 1.1rem; overflow-wrap: anywhere; }
.login-form h2 { font-size: 1.25rem; line-height: 1.4; margin-bottom: 16px; }
.join-trap { position: absolute; left: -10000px; }
</style>
