<script setup>
// The client's invoice at its private no-login link (sent by SMS/WhatsApp/email - see
// payments/invoices.py). Shows the bill, then Pay now: an M-Pesa PIN prompt to the number on the
// invoice (shown masked) or any number they type, paid straight into the company Paybill/bank
// account. Without Daraja keys configured, only the manual Paybill details are shown.
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import apiClient from '../api/client'
import PaymentDetails from '../components/PaymentDetails.vue'
import MpesaWaiting from '../components/payments/MpesaWaiting.vue'
import PayeeLine from '../components/payments/PayeeLine.vue'
import PhoneInput from '../components/PhoneInput.vue'
import { bookingRef } from '../utils/bookingRef'

const route = useRoute()
const token = route.params.token

const invoice = ref(null)
const loading = ref(true)
const loadError = ref('')

const phone = ref('') // empty = the number on the invoice
const amount = ref('')
const submitting = ref(false)
const error = ref('')
const outcome = ref('') // '' | 'waiting' | 'successful' | 'failed' | 'timeout'
// The manual details are a backup a link away when the M-Pesa prompt is available.
const showManual = ref(false)
const mpesaReceipt = ref('')

const MAX_POLL_ATTEMPTS = 30 // ~90s at 3s intervals
let pollTimer = null

const isPaid = computed(() => invoice.value && Number(invoice.value.balance_due) <= 0)
const pdfUrl = computed(() => `${import.meta.env.VITE_API_BASE_URL}/invoices/${token}/pdf/`)

function formatKes(value) {
  return `KES ${Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 })}`
}

function formatDate(value) {
  if (!value) return ''
  return new Date(value).toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' })
}

async function load() {
  try {
    const { data } = await apiClient.get(`/invoices/${token}/`)
    invoice.value = data
    if (!amount.value) amount.value = String(Math.ceil(Number(data.balance_due)))
  } catch (err) {
    loadError.value =
      err.response?.status === 404
        ? 'This invoice link has expired or is no longer valid. Please ask SilverLake for a new one.'
        : 'Could not load this invoice. Please check your connection and try again.'
  } finally {
    loading.value = false
  }
}

function stopPolling() {
  clearInterval(pollTimer)
  pollTimer = null
}

function startPolling(paymentId) {
  let attempts = 0
  stopPolling()
  pollTimer = setInterval(async () => {
    attempts += 1
    try {
      const { data } = await apiClient.get(`/invoices/${token}/payments/${paymentId}/`)
      if (data.status === 'successful') {
        stopPolling()
        mpesaReceipt.value = data.receipt || ''
        outcome.value = 'successful'
        load()
        return
      }
      if (data.status === 'failed') {
        stopPolling()
        outcome.value = 'failed'
        return
      }
    } catch {
      // keep trying until the attempt limit below
    }
    if (attempts >= MAX_POLL_ATTEMPTS) {
      stopPolling()
      outcome.value = 'timeout'
    }
  }, 3000)
}

onMounted(load)
onUnmounted(stopPolling)

async function payNow() {
  submitting.value = true
  error.value = ''
  outcome.value = ''
  try {
    const { data } = await apiClient.post(`/invoices/${token}/pay/`, {
      phone_number: phone.value,
      amount: amount.value,
    })
    outcome.value = 'waiting'
    startPolling(data.payment_id)
  } catch (err) {
    error.value = err.response?.data?.detail || 'Could not send the M-Pesa prompt. Please pay from the M-Pesa menu.'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="bg-page">
    <div class="mx-auto max-w-xl px-4 py-12 sm:px-6">
      <h1 class="text-center font-display text-3xl font-bold text-foreground">Invoice</h1>
      <p class="mt-1 text-center text-sm text-foreground-subtle">SilverLake Car Rentals</p>

      <p v-if="loading" class="mt-10 text-center text-foreground-muted">Loading...</p>
      <p
        v-else-if="loadError"
        class="mt-10 rounded-xl border border-border-subtle bg-surface p-6 text-center text-foreground-muted"
      >
        {{ loadError }}
      </p>

      <template v-else>
        <!-- The bill -->
        <section class="mt-8 rounded-xl border border-border-subtle bg-surface p-5">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <p class="text-sm text-foreground-subtle">Invoice</p>
              <p class="font-display text-lg font-bold text-foreground">{{ invoice.number }}</p>
            </div>
            <div class="text-right text-sm text-foreground-muted">
              <p>Issued {{ formatDate(invoice.created_at) }}</p>
              <p v-if="invoice.due_date" :class="invoice.status === 'overdue' ? 'font-semibold text-danger' : ''">
                Due {{ formatDate(invoice.due_date) }}
              </p>
            </div>
          </div>

          <dl class="mt-4 space-y-1 border-t border-border-subtle pt-4 text-sm">
            <div class="flex justify-between gap-4">
              <dt class="text-foreground-subtle">Billed to</dt>
              <dd class="text-right text-foreground">
                {{ invoice.customer_name }}<span v-if="invoice.company_name">, {{ invoice.company_name }}</span>
              </dd>
            </div>
            <div class="flex justify-between gap-4">
              <dt class="text-foreground-subtle">Trip</dt>
              <dd class="text-right text-foreground">
                {{ invoice.vehicle_name }} · {{ invoice.service_type }} · booking {{ bookingRef(invoice.booking_id) }}
              </dd>
            </div>
            <div class="flex justify-between gap-4">
              <dt class="text-foreground-subtle">Dates</dt>
              <dd class="text-right text-foreground">
                {{ formatDate(invoice.start_date) }} – {{ formatDate(invoice.end_date) }}
              </dd>
            </div>
            <div v-if="invoice.note" class="flex justify-between gap-4">
              <dt class="text-foreground-subtle">Note</dt>
              <dd class="text-right text-foreground">{{ invoice.note }}</dd>
            </div>
          </dl>

          <dl class="mt-4 space-y-1 border-t border-border-subtle pt-4 text-sm">
            <div class="flex justify-between">
              <dt class="text-foreground-subtle">Trip total</dt>
              <dd class="text-foreground">{{ formatKes(invoice.total_amount) }}</dd>
            </div>
            <div class="flex justify-between">
              <dt class="text-foreground-subtle">Paid so far</dt>
              <dd class="text-foreground">{{ formatKes(invoice.amount_paid) }}</dd>
            </div>
            <div class="flex justify-between pt-2 text-base font-bold">
              <dt class="text-foreground">{{ isPaid ? 'Balance' : 'Amount due' }}</dt>
              <dd :class="isPaid ? 'text-success' : 'text-accent'">
                {{ isPaid ? 'Paid in full' : formatKes(invoice.balance_due) }}
              </dd>
            </div>
          </dl>

          <a
            :href="pdfUrl"
            target="_blank"
            rel="noopener"
            class="mt-4 inline-block text-sm font-semibold text-accent hover:text-accent-strong"
          >
            Download PDF
          </a>
        </section>

        <!-- Paid -->
        <section
          v-if="isPaid"
          class="mt-6 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-5 text-center text-success"
        >
          <p class="font-semibold">This invoice is paid. Thank you!</p>
          <p v-if="mpesaReceipt" class="mt-1 text-sm">
            M-Pesa receipt <span class="font-mono font-semibold">{{ mpesaReceipt }}</span>
          </p>
        </section>

        <!-- Pay now -->
        <template v-else>
          <section
            v-if="invoice.can_prompt && outcome === 'waiting'"
            class="mt-6 rounded-xl border border-border-subtle bg-surface p-5"
          >
            <MpesaWaiting
              :phone-label="phone || invoice.phone_masked || 'your phone'"
              :amount-label="`KES ${Number(amount || 0).toLocaleString()}`"
              @resend="payNow"
              @manual="showManual = true"
            />
          </section>
          <section v-else-if="invoice.can_prompt" class="mt-6 rounded-xl border border-border-subtle bg-surface p-5">
            <h2 class="font-semibold text-foreground">Pay with M-Pesa</h2>
            <p class="mt-1 text-sm text-foreground-muted">
              You'll get an M-Pesa PIN prompt on your phone. Enter your PIN to pay.
            </p>

            <label class="mt-4 block text-sm text-foreground-muted">M-Pesa number</label>
            <PhoneInput v-model="phone" class="mt-1" />
            <p v-if="invoice.phone_masked && !phone" class="mt-1 text-xs text-foreground-subtle">
              Leave empty to use {{ invoice.phone_masked }}.
            </p>

            <label class="mt-4 block text-sm text-foreground-muted">Amount (KES)</label>
            <input
              v-model="amount"
              type="number"
              min="1"
              step="1"
              class="mt-1 w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
            />

            <p
              v-if="error"
              class="mt-3 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2.5 text-sm text-danger"
            >
              {{ error }}
            </p>

            <button
              :disabled="submitting || outcome === 'waiting'"
              class="mt-4 w-full rounded-md bg-accent-bg px-4 py-2.5 font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
              @click="payNow"
            >
              {{ submitting ? 'Sending prompt...' : `Pay KES ${Number(amount || 0).toLocaleString()} now` }}
            </button>
            <PayeeLine :destination="invoice.payment_destination" />

            <p v-if="outcome === 'waiting'" class="mt-3 text-sm text-foreground-secondary">
              Check your phone and enter your M-Pesa PIN. This page updates once the payment goes through.
            </p>
            <p v-else-if="outcome === 'successful'" class="mt-3 text-sm font-semibold text-success">
              Payment received. Thank you!
            </p>
            <p v-else-if="outcome === 'failed'" class="mt-3 text-sm text-danger">
              The payment was cancelled or didn't go through. You can try again.
            </p>
            <p v-else-if="outcome === 'timeout'" class="mt-3 text-sm text-foreground-muted">
              We haven't heard back from M-Pesa yet. If you paid, this page will show it shortly.
            </p>
          </section>

          <button
            v-if="invoice.can_prompt && !showManual"
            type="button"
            class="mt-4 text-sm font-semibold text-accent hover:text-accent-strong"
            @click="showManual = true"
          >
            Paying from the M-Pesa menu or your bank instead?
          </button>
          <section
            v-else
            class="mt-6 rounded-xl border border-border-subtle bg-surface p-5 text-sm text-foreground-secondary"
          >
            <p class="mb-2 text-xs font-semibold uppercase tracking-wide text-foreground-subtle">
              {{ invoice.can_prompt ? 'Or pay from the M-Pesa menu' : 'How to pay' }}
            </p>
            <PaymentDetails :destination="invoice.payment_destination" />
            <p class="mt-2 text-xs text-foreground-subtle">
              Payments made this way are matched by our team, so your invoice may take a little while to show as paid.
            </p>
          </section>
        </template>
      </template>
    </div>
  </div>
</template>
