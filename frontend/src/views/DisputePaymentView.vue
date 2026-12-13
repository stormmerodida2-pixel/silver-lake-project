<script setup>
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import apiClient from '../api/client'
import { bookingRef } from '../utils/bookingRef'

const route = useRoute()

const payment = ref(null)
const loading = ref(true)
const loadError = ref('')

const note = ref('')
const submitting = ref(false)
const submitError = ref('')
const submitted = ref(false)

function url() {
  return `/pay/${route.params.token}/payments/${route.params.paymentId}/dispute/`
}

async function loadPayment() {
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await apiClient.get(url())
    payment.value = data
  } catch {
    loadError.value = 'This dispute link is invalid, or this payment is not a cash payment that can be disputed.'
  } finally {
    loading.value = false
  }
}

async function submitDispute() {
  submitError.value = ''
  submitting.value = true
  try {
    await apiClient.post(url(), { note: note.value.trim() })
    submitted.value = true
  } catch {
    submitError.value = 'Could not record your dispute. Please try again, or contact us directly.'
  } finally {
    submitting.value = false
  }
}

onMounted(loadPayment)
</script>

<template>
  <div class="min-h-screen bg-page">
    <div class="mx-auto max-w-lg px-4 py-16 sm:px-6">
      <div class="text-center">
        <h1 class="font-display text-2xl font-bold text-foreground">Dispute a Cash Payment</h1>
        <p class="mt-2 text-sm text-foreground-subtle">SilverLake Car Rentals</p>
      </div>

      <div v-if="loading" class="mt-10 h-56 animate-pulse rounded-2xl border border-border-subtle bg-surface" />
      <div
        v-else-if="loadError"
        class="mt-10 rounded-xl border border-red-500/20 bg-red-500/10 p-6 text-center text-danger"
      >
        {{ loadError }}
      </div>

      <template v-else-if="payment">
        <div class="mt-8 rounded-2xl border border-border-subtle bg-surface p-6">
          <p class="text-sm text-foreground-subtle">Cash payment on booking {{ bookingRef(payment.booking_id) }}</p>
          <p class="mt-1 font-display text-2xl font-bold text-foreground">
            KES {{ Number(payment.amount).toLocaleString() }}
          </p>
          <p class="mt-1 text-xs text-foreground-subtle">Recorded {{ new Date(payment.created_at).toLocaleString() }}</p>
        </div>

        <div
          v-if="submitted || payment.is_disputed"
          class="mt-6 rounded-2xl border border-emerald-500/20 bg-emerald-500/10 p-6 text-center"
        >
          <div
            class="mx-auto flex h-14 w-14 items-center justify-center rounded-full bg-emerald-500/10 text-success"
          >
            <svg class="h-7 w-7" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M5 13l4 4L19 7" />
            </svg>
          </div>
          <h2 class="mt-4 font-display text-lg font-bold text-foreground">Dispute Recorded</h2>
          <p class="mt-2 text-sm text-foreground-muted">
            This payment is on hold pending review. Our team will follow up with you directly.
          </p>
        </div>

        <div v-else class="mt-6 space-y-4 rounded-2xl border border-border-subtle bg-surface p-6">
          <p class="text-sm text-foreground-muted">
            If you never made this payment, or the amount is wrong, let us know below. This will place the payment on
            hold until we've looked into it.
          </p>
          <div>
            <label class="mb-1 block text-sm text-foreground-muted">What happened? (optional)</label>
            <textarea
              v-model="note"
              rows="3"
              placeholder="e.g. I never paid this, or the amount I paid was different"
              class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-foreground placeholder-foreground-subtle focus:border-accent-border focus:outline-none"
            ></textarea>
          </div>

          <p v-if="submitError" class="text-sm text-danger">{{ submitError }}</p>

          <button
            :disabled="submitting"
            class="w-full rounded-md bg-accent-bg px-4 py-2.5 font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
            @click="submitDispute"
          >
            {{ submitting ? 'Submitting...' : 'Dispute This Payment' }}
          </button>
        </div>
      </template>
    </div>
  </div>
</template>
