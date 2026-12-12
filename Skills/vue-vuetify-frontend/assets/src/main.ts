// vuetify/styles を必ず最初に読む。先頭で CSS の層（@layer）の順番を宣言しているので、
// 部品の CSS（vuetify/components など）が先に読まれると順番が逆になり、
// リセットが部品より強くなって v-container などの余白が消える（Vuetify 4）。
import 'vuetify/styles'
import { createApp } from 'vue'
import { createVuetify } from 'vuetify'
import { createRouter, createWebHistory } from 'vue-router'
import * as components from 'vuetify/components'
import * as directives from 'vuetify/directives'
import '@mdi/font/css/materialdesignicons.css'

// トークンを先に読む。base.css がトークンを参照するので順番を入れ替えない。
import './styles/tokens.css'
import './styles/base.css'

import App from './App.vue'
import HomeView from './views/HomeView.vue'

import { vuetifyOptions } from './styles/vuetify-defaults'

const vuetify = createVuetify({ components, directives, ...vuetifyOptions })

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/',                component: HomeView },
    // 未知のパスはトップに戻す。backend 側の SPA フォールバックと役割が揃う。
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

createApp(App).use(vuetify).use(router).mount('#app')
