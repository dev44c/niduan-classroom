import { createApp } from 'vue'
import './styles/tokens.css'
import { initStudentTheme } from './theme'
import App from './App.vue'

initStudentTheme()
createApp(App).mount('#app')
