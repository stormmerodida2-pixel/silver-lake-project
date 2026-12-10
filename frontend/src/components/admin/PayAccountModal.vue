<script setup>
// A platform admin editing where a fleet partner or driver-partner gets paid, from the Fleet
// Partners / Drivers lists. Wraps PayAccountForm; `endpoint` carries ?organization= or ?driver=.
import PayAccountForm from '../PayAccountForm.vue'

defineProps({
  modelValue: { type: Boolean, required: true },
  endpoint: { type: String, default: '' },
  title: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue'])
</script>

<template>
  <Teleport to="body">
    <Transition name="modal-fade">
      <div
        v-if="modelValue && endpoint"
        class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/70 px-4 py-8 backdrop-blur-sm"
        @click.self="emit('update:modelValue', false)"
      >
        <div class="w-full max-w-xl rounded-2xl border border-border bg-surface p-6 shadow-2xl sm:p-8">
          <div class="mb-5 flex items-start justify-between gap-4">
            <h2 class="font-display text-xl font-bold text-foreground">Where {{ title }} gets paid</h2>
            <button
              class="text-foreground-muted transition-colors hover:text-foreground"
              aria-label="Close"
              @click="emit('update:modelValue', false)"
            >
              <svg class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
          <PayAccountForm :endpoint="endpoint" />
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
