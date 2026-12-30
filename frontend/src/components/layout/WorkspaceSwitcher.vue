<script setup lang="ts">
import { computed } from 'vue'
import { useSession } from '../../composables/useSession'

defineEmits<{ choose: [id: number] }>()
const { user } = useSession()
const options = computed(() => user.value?.workspaces.map(item => ({ value: item.id, label: item.archived ? `${item.name} (zarchiwizowana)` : item.name })) ?? [])
</script>

<template>
  <q-select
    class="workspace-switcher" dark :options-dark="$q.dark.isActive" outlined dense emit-value map-options label="Organizacja"
    :model-value="user?.workspace?.id" :options="options" @update:model-value="id => $emit('choose', id)"
  />
</template>

<style scoped>
.workspace-switcher { margin: -12px 16px 16px; overflow-wrap: anywhere; }
</style>
