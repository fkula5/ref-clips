import { createApp } from 'vue'
import { Dialog, Quasar } from 'quasar'
import pl from 'quasar/lang/pl'
import '@quasar/extras/material-icons/material-icons.css'
import 'quasar/src/css/index.sass'
import './style.css'
import App from './App.vue'
import router from './router'
import { getThemePreference } from './theme'
import { reveal } from './utils/reveal'

createApp(App)
  .use(Quasar, {
    lang: pl,
    plugins: { Dialog },
    config: { dark: getThemePreference() },
  })
  .use(router)
  .directive('reveal', reveal)
  .mount('#app')
