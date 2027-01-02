<script setup lang="ts">
defineProps<{ audience: 'joining' | 'approving' }>()
</script>

<template>
  <q-banner class="notice-warning q-my-md" role="note">
    <template v-if="audience === 'joining'">Po przyjęciu organizacja zobaczy całą historię Twoich meczów jako sędziego, także wcześniejszych: nagrania, klipy, protokoły i pozostałych sędziów z obsady.</template>
    <template v-else>Po przyjęciu organizacja zobaczy całą historię meczów tej osoby jako sędziego, także wcześniejszych: nagrania, klipy, protokoły i pozostałych sędziów z obsady.</template>
  </q-banner>
</template>
