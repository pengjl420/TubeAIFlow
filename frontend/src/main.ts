import { createApp } from 'vue'

import App from './App.vue'
import router from './router'
import './styles.css'
import './settings-design.css'
import './ui-foundation.css'

createApp(App)
  .use(router)
  .mount('#app')
