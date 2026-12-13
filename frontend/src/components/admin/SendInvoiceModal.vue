<script setup>
// Staff side of client invoices (see payments/invoices.py) - modelled on Rentipay's Send
// invoice page: raise a numbered invoice for a booking, confirm the client's phone/email, then
// send it by SMS, email (PDF attached) or WhatsApp, copy its private link, or send an M-Pesa
// PIN prompt straight to the client's phone and watch for the payment.
import { onUnmounted, reactive, ref, watch } from 'vue'

import apiClient from '../../api/client'
import { showToast } from '../../utils/dialogs'
import PhoneInput from '../PhoneInput.vue'
import { bookingRef } from '../../utils/bookingRef'

const props = defineProps({
  modelValue: { type: Boolean, required: true },
  booking: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue', 'paid'])

const invoices = ref([])
const loading = ref(false)
const error = ref('')
const busy = ref('') // '<invoiceId>:<action>' while a request is in flight
const creating = ref(false)
const form = reactive({ amount: '', due_date: '', phone_number: '', email: '', note: '' })
// Per-invoice M-Pesa prompt state: { [invoiceId]: { open, phone, amount, outcome, paymentId } }
const prompts = reactive({})

const STATUS_STYLES = {
  unpaid: 'bg-surface-2 text-foreground-secondary',
  partly_paid: 'bg-accent-bg/15 text-accent',
  paid: 'bg-emerald-500/15 text-success',
  overdue: 'bg-red-500/15 text-danger',
  cancelled: 'bg-surface-2 text-foreground-subtle line-through',
}
const STATUS_LABELS = {
  unpaid: 'Unpaid',
  partly_paid: 'Partly paid',
  paid: 'Paid',
  overdue: 'Overdue',
  cancelled: 'Cancelled',
}

function close() {
  stopAllPolling()
  emit('update:modelValue', false)
}

function resetForm() {
  Object.assign(form, {
    amount: props.booking ? String(Number(props.booking.balance_due)) : '',
    due_date: '',
    phone_number: props.booking?.customer_phone || '',
    email: props.booking?.customer_email || '',
    note: '',
  })
}

async function load() {
  if (!props.booking) return
  loading.value = true
  error.value = ''
  try {
    const { data } = await apiClient.get('/admin/invoices/', { params: { booking: props.booking.id } })
    invoices.value = data.results ?? data
  } catch {
    error.value = 'Could not load invoices for this booking.'
  } finally {
    loading.value = false
  }
}

watch(
  () => props.modelValue,
  (open) => {
    if (open) {
      resetForm()
      load()
    }
  },
  { immediate: true },
)

function apiError(err, fallback) {
  return err.response?.data?.detail || fallback
}

function replace(updated) {
  invoices.value = invoices.value.map((inv) => (inv.id === updated.id ? { ...inv, ...updated } : inv))
}

async function createInvoice() {
  creating.value = true
  error.value = ''
  try {
    const { data } = await apiClient.post('/admin/invoices/', { booking: props.booking.id, ...form })
    invoices.value = [data, ...invoices.value]
    showToast(`Invoice ${data.number} created`)
  } catch (err) {
    error.value = apiError(err, 'Could not create the invoice.')
  } finally {
    creating.value = false
  }
}

async function send(invoice, how) {
  busy.value = `${invoice.id}:${how}`
  error.value = ''
  try {
    const { data } = await apiClient.post(`/admin/invoices/${invoice.id}/${how}/`, {
      phone_number: invoice.phone_number,
      email: invoice.email,
    })
    replace(data)
    if (how === 'whatsapp') {
      window.open(data.whatsapp_url, '_blank', 'noopener')
    } else {
      showToast(how === 'send-sms' ? `Invoice sent by SMS` : `Invoice emailed to ${data.email}`)
    }
  } catch (err) {
    error.value = apiError(err, 'Could not send the invoice.')
  } finally {
    busy.value = ''
  }
}

async function copyLink(invoice) {
  try {
    await navigator.clipboard.writeText(invoice.url)
    showToast('Invoice link copied')
  } catch {
    window.prompt('Copy the invoice link:', invoice.url)
  }
}

async function downloadPdf(invoice) {
  busy.value = `${invoice.id}:pdf`
  try {
    const response = await apiClient.get(`/admin/invoices/${invoice.id}/pdf/`, { responseType: 'blob' })
    const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `${invoice.number}.pdf`
    link.click()
    window.URL.revokeObjectURL(url)
  } catch {
    error.value = 'Could not download the PDF.'
  } finally {
    busy.value = ''
  }
}

async function cancelInvoice(invoice) {
  busy.value = `${invoice.id}:cancel`
  try {
    const { data } = await apiClient.post(`/admin/invoices/${invoice.id}/cancel/`)
    replace(data)
  } catch (err) {
    error.value = apiError(err, 'Could not cancel the invoice.')
  } finally {
    busy.value = ''
  }
}

// ── M-Pesa prompt ────────────────────────────────────────────────────────────
const pollTimers = {}
const MAX_POLL_ATTEMPTS = 30 // ~90s at 3s intervals

function openPrompt(invoice) {
  prompts[invoice.id] = {
    open: true,
    phone: invoice.phone_number,
    amount: String(Number(invoice.balance_due)),
    outcome: '',
    error: '',
    paymentId: null,
  }
}

async function sendPrompt(invoice) {
  const state = prompts[invoice.id]
  busy.value = `${invoice.id}:prompt`
  state.error = ''
  state.outcome = ''
  try {
    const { data } = await apiClient.post(`/admin/invoices/${invoice.id}/prompt/`, {
      phone_number: state.phone,
      amount: state.amount,
    })
    state.paymentId = data.payment_id
    state.outcome = 'waiting'
    pollPayment(invoice)
  } catch (err) {
    state.error = apiError(err, 'Could not send the M-Pesa prompt.')
  } finally {
    busy.value = ''
  }
}

function pollPayment(invoice) {
  const state = prompts[invoice.id]
  let attempts = 0
  clearInterval(pollTimers[invoice.id])
  pollTimers[invoice.id] = setInterval(async () => {
    attempts += 1
    try {
      const { data } = await apiClient.get(`/admin/invoices/${invoice.id}/payments/${state.paymentId}/`)
      if (data.status === 'successful') {
        clearInterval(pollTimers[invoice.id])
        state.outcome = 'successful'
        emit('paid')
        load()
        return
      }
      if (data.status === 'failed') {
        clearInterval(pollTimers[invoice.id])
        state.outcome = 'failed'
        return
      }
    } catch {
      // keep trying until the attempt limit below
    }
    if (attempts >= MAX_POLL_ATTEMPTS) {
      clearInterval(pollTimers[invoice.id])
      state.outcome = 'timeout'
    }
  }, 3000)
}

function stopAllPolling() {
  Object.values(pollTimers).forEach(clearInterval)
}

onUnmounted(stopAllPolling)

function sentLabel(invoice) {
  if (!invoice.sent_at) return 'Not sent yet'
  const via = invoice.sent_via
    .split(',')
    .filter(Boolean)
    .map((m) => ({ sms: 'SMS', email: 'email', whatsapp: 'WhatsApp' })[m] || m)
    .join(', ')
  return `Sent by ${via} · ${new Date(invoice.sent_at).toLocaleString()}`
}
</script>

<template>
  <Teleport to="body">
    <Transition name="modal-fade">
      <div
        v-if="modelValue && booking"
        class="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-black/70 px-4 py-8 backdrop-blur-sm"
        @click.self="close"
      >
        <div class="w-full max-w-2xl rounded-2xl border border-border bg-surface p-6 shadow-2xl sm:p-8">
          <div class="mb-5 flex items-start justify-between gap-4">
            <div>
              <h2 class="font-display text-xl font-bold text-foreground">Invoices</h2>
              <p class="mt-1 text-sm text-foreground-muted">
                Booking {{ bookingRef(booking.id) }} · {{ booking.customer_name }} · {{ booking.vehicle_name }} · Balance KES
                {{ Number(booking.balance_due).toLocaleString() }}
              </p>
            </div>
            <button
              class="text-foreground-muted transition-colors hover:text-foreground"
              aria-label="Close"
              @click="close"
            >
              <svg class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>

          <p v-if="error" class="mb-4 rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">{{ error }}</p>

          <!-- New invoice -->
          <form class="space-y-3 rounded-xl border border-border-subtle bg-page p-4" @submit.prevent="createInvoice">
            <h3 class="text-sm font-semibold text-foreground">New invoice</h3>
            <div class="grid gap-3 sm:grid-cols-2">
              <label class="block text-xs text-foreground-muted">
                Amount (KES)
                <input
                  v-model="form.amount"
                  type="number"
                  min="1"
                  step="0.01"
                  class="mt-1 w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
                />
              </label>
              <label class="block text-xs text-foreground-muted">
                Due date (optional)
                <input
                  v-model="form.due_date"
                  type="date"
                  class="mt-1 w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
                />
              </label>
              <div class="block text-xs text-foreground-muted">
                Client's phone (gets the SMS and M-Pesa prompt)
                <div class="mt-1"><PhoneInput v-model="form.phone_number" /></div>
              </div>
              <label class="block text-xs text-foreground-muted">
                Client's email (optional)
                <input
                  v-model="form.email"
                  type="email"
                  class="mt-1 w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
                />
              </label>
            </div>
            <label class="block text-xs text-foreground-muted">
              Note on the invoice (optional)
              <input
                v-model="form.note"
                type="text"
                maxlength="200"
                placeholder="e.g. PO 4471, airport transfer"
                class="mt-1 w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
              />
            </label>
            <p class="text-xs text-foreground-subtle">Leave the due date empty to use the default.</p>
            <button
              type="submit"
              :disabled="creating"
              class="rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
            >
              {{ creating ? 'Creating...' : 'Create invoice' }}
            </button>
          </form>

          <!-- Existing invoices -->
          <p v-if="loading" class="mt-6 text-sm text-foreground-muted">Loading invoices...</p>
          <p v-else-if="!invoices.length" class="mt-6 text-sm text-foreground-subtle">
            No invoices for this booking yet.
          </p>
          <ul v-else class="mt-6 space-y-3">
            <li
              v-for="invoice in invoices"
              :key="invoice.id"
              class="rounded-xl border border-border-subtle bg-page p-4"
              :data-invoice="invoice.number"
            >
              <div class="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <p class="font-semibold text-foreground">{{ invoice.number }}</p>
                  <p class="text-xs text-foreground-subtle">
                    Due now KES {{ Number(invoice.balance_due).toLocaleString() }}
                    <span v-if="invoice.due_date"> · due {{ invoice.due_date }}</span>
                    · {{ invoice.phone_number || 'no phone' }}<span v-if="invoice.email"> · {{ invoice.email }}</span>
                  </p>
                  <p class="text-xs text-foreground-subtle">{{ sentLabel(invoice) }}</p>
                </div>
                <span class="rounded-full px-2 py-0.5 text-xs font-semibold" :class="STATUS_STYLES[invoice.status]">
                  {{ STATUS_LABELS[invoice.status] || invoice.status }}
                </span>
              </div>

              <div v-if="invoice.status !== 'cancelled'" class="mt-3 flex flex-wrap gap-2">
                <button
                  class="rounded-md border border-border px-2.5 py-1 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent"
                  @click="copyLink(invoice)"
                >
                  Copy link
                </button>
                <button
                  :disabled="!!busy || !invoice.phone_number"
                  class="rounded-md border border-border px-2.5 py-1 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
                  @click="send(invoice, 'send-sms')"
                >
                  {{ busy === `${invoice.id}:send-sms` ? 'Sending...' : 'Send SMS' }}
                </button>
                <button
                  :disabled="!!busy || !invoice.email"
                  class="rounded-md border border-border px-2.5 py-1 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
                  @click="send(invoice, 'send-email')"
                >
                  {{ busy === `${invoice.id}:send-email` ? 'Sending...' : 'Email with PDF' }}
                </button>
                <button
                  :disabled="!!busy || !invoice.phone_number"
                  class="rounded-md border border-emerald-500 px-2.5 py-1 text-xs font-semibold text-success hover:bg-emerald-500 hover:text-on-accent disabled:opacity-50"
                  @click="send(invoice, 'whatsapp')"
                >
                  WhatsApp
                </button>
                <button
                  v-if="Number(invoice.balance_due) > 0"
                  :disabled="!!busy"
                  class="rounded-md bg-accent-bg px-2.5 py-1 text-xs font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-50"
                  @click="openPrompt(invoice)"
                >
                  Send M-Pesa prompt
                </button>
                <button
                  :disabled="!!busy"
                  class="rounded-md border border-border px-2.5 py-1 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
                  @click="downloadPdf(invoice)"
                >
                  {{ busy === `${invoice.id}:pdf` ? 'Downloading...' : 'PDF' }}
                </button>
                <button
                  v-if="invoice.status !== 'paid'"
                  :disabled="!!busy"
                  class="rounded-md border border-danger-border px-2.5 py-1 text-xs font-semibold text-danger hover:bg-red-500 hover:text-foreground disabled:opacity-50"
                  @click="cancelInvoice(invoice)"
                >
                  Cancel
                </button>
              </div>

              <div
                v-if="prompts[invoice.id]?.open"
                class="mt-3 space-y-2 rounded-lg border border-border bg-surface p-3"
              >
                <p class="text-xs text-foreground-muted">
                  The client gets an M-Pesa PIN prompt on this phone. The money goes straight to the company Paybill.
                </p>
                <div class="grid gap-2 sm:grid-cols-2">
                  <PhoneInput v-model="prompts[invoice.id].phone" />
                  <input
                    v-model="prompts[invoice.id].amount"
                    type="number"
                    min="1"
                    step="1"
                    aria-label="Amount (KES)"
                    class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
                  />
                </div>
                <div class="flex items-center gap-2">
                  <button
                    :disabled="!!busy || prompts[invoice.id].outcome === 'waiting'"
                    class="rounded-md bg-accent-bg px-3 py-1.5 text-xs font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-50"
                    @click="sendPrompt(invoice)"
                  >
                    {{ busy === `${invoice.id}:prompt` ? 'Sending...' : 'Send prompt' }}
                  </button>
                  <button
                    class="text-xs text-foreground-muted hover:text-foreground"
                    @click="prompts[invoice.id].open = false"
                  >
                    Close
                  </button>
                </div>
                <p v-if="prompts[invoice.id].error" class="text-xs text-danger">{{ prompts[invoice.id].error }}</p>
                <p v-if="prompts[invoice.id].outcome === 'waiting'" class="text-xs text-foreground-secondary">
                  Prompt sent. Waiting for the client to enter their M-Pesa PIN...
                </p>
                <p v-else-if="prompts[invoice.id].outcome === 'successful'" class="text-xs font-semibold text-success">
                  Paid. The booking has been updated.
                </p>
                <p v-else-if="prompts[invoice.id].outcome === 'failed'" class="text-xs text-danger">
                  The client cancelled the prompt or the payment failed. You can send it again.
                </p>
                <p v-else-if="prompts[invoice.id].outcome === 'timeout'" class="text-xs text-foreground-muted">
                  No answer yet. If the client pays later, the invoice updates by itself.
                </p>
              </div>
            </li>
          </ul>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
