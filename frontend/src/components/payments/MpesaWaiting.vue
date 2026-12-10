<script setup>
// The moment after Pay is tapped: "check your phone", a countdown, then "Send again" (Safaricom
// - and our own cooldown - won't take a second prompt for the same booking within a minute) and
// the pay-by-hand backup. Shared by the booking, pay and invoice pages.
import { onMounted, onUnmounted, ref } from 'vue'

defineProps({
  phoneLabel: { type: String, default: 'your phone' },
  amountLabel: { type: String, default: '' },
})
const emit = defineEmits(['resend', 'manual'])

const WAIT_SECONDS = 60
const secondsLeft = ref(WAIT_SECONDS)
let timer = null

function start() {
  secondsLeft.value = WAIT_SECONDS
  clearInterval(timer)
  timer = setInterval(() => {
    secondsLeft.value = Math.max(0, secondsLeft.value - 1)
    if (secondsLeft.value === 0) clearInterval(timer)
  }, 1000)
}

function resend() {
  start()
  emit('resend')
}

onMounted(start)
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="text-center" data-testid="mpesa-waiting">
    <div class="mx-auto flex h-16 w-16 items-center justify-center rounded-full bg-accent-bg/10 text-accent">
      <svg class="h-8 w-8" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          d="M10.5 1.5H8.25A2.25 2.25 0 006 3.75v16.5a2.25 2.25 0 002.25 2.25h7.5A2.25 2.25 0 0018 20.25V3.75a2.25 2.25 0 00-2.25-2.25H13.5m-3 0V3h3V1.5m-3 0h3m-3 18.75h3"
        />
      </svg>
    </div>
    <h2 class="mt-4 font-display text-xl font-bold text-foreground">Check your phone</h2>
    <p class="mt-2 text-sm text-foreground-muted">
      We've sent an M-Pesa prompt{{ amountLabel ? ` for ${amountLabel}` : '' }} to {{ phoneLabel }}. Enter your M-Pesa
      PIN to pay.
    </p>
    <p v-if="secondsLeft > 0" class="mt-4 text-sm text-foreground-secondary">
      <span class="inline-block h-2 w-2 animate-pulse rounded-full bg-accent align-middle" />
      Waiting for M-Pesa... {{ secondsLeft }}s
    </p>
    <div v-else class="mt-4 space-y-2">
      <p class="text-sm text-foreground-secondary">Didn't get the prompt, or closed it by mistake?</p>
      <button
        type="button"
        class="rounded-md bg-accent-bg px-5 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover"
        @click="resend"
      >
        Send again
      </button>
    </div>
    <button
      type="button"
      class="mt-4 block w-full text-sm font-semibold text-accent hover:text-accent-strong"
      @click="emit('manual')"
    >
      Pay from the M-Pesa menu or your bank instead
    </button>
    <p class="mt-3 text-xs text-foreground-subtle">This page updates by itself once your payment goes through.</p>
  </div>
</template>
