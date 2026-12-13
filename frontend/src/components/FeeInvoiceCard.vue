<script setup>
// One monthly platform-fee invoice (payments.platform_fees). `mode`:
// - 'owner': a fleet partner or driver-partner paying their own - Pay now sends an M-Pesa
//   prompt to their phone, into SilverLake's account;
// - 'platform': a SilverLake admin - record a manual payment, remind, keep cars listed, cancel.
import { computed, onUnmounted, ref } from 'vue'

import apiClient from '../api/client'
import PhoneInput from './PhoneInput.vue'
import { bookingRef } from '../utils/bookingRef'

const props = defineProps({
  invoice: { type: Object, required: true },
  mode: { type: String, default: 'owner' },
  endpointBase: { type: String, required: true }, // '/admin/platform-fees' | '/driver/platform-fees'
})
const emit = defineEmits(['updated'])

const STATUS = {
  unpaid: ['Unpaid', 'bg-surface-2 text-foreground-secondary'],
  partly_paid: ['Partly paid', 'bg-accent-bg/15 text-accent'],
  paid: ['Paid', 'bg-emerald-500/15 text-success'],
  overdue: ['Overdue', 'bg-red-500/15 text-danger'],
  cancelled: ['Cancelled', 'bg-surface-2 text-foreground-subtle line-through'],
}

const open = ref(false)
const busy = ref('')
const error = ref('')
const phone = ref('')
const amount = ref('')
const reference = ref('')
const outcome = ref('') // '' | waiting | successful | failed | timeout
let timer = null

const url = computed(() => `${props.endpointBase}/${props.invoice.id}`)
const month = computed(() =>
  new Date(props.invoice.period).toLocaleDateString('en-KE', { month: 'long', year: 'numeric' }),
)
const payable = computed(() => !['paid', 'cancelled'].includes(props.invoice.status))

function kes(value) {
  return `KES ${Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 })}`
}

async function call(name, fn) {
  busy.value = name
  error.value = ''
  try {
    await fn()
  } catch (err) {
    error.value = err.response?.data?.detail || 'Something went wrong. Please try again.'
  } finally {
    busy.value = ''
  }
}

function pay() {
  return call('pay', async () => {
    const { data } = await apiClient.post(`${url.value}/pay/`, {
      phone_number: phone.value,
      amount: amount.value || undefined,
    })
    outcome.value = 'waiting'
    poll(data.payment_id)
  })
}

function poll(paymentId) {
  let attempts = 0
  clearInterval(timer)
  timer = setInterval(async () => {
    attempts += 1
    try {
      const { data } = await apiClient.get(`${url.value}/payments/${paymentId}/`)
      if (data.status !== 'pending') {
        clearInterval(timer)
        outcome.value = data.status === 'successful' ? 'successful' : 'failed'
        if (data.status === 'successful') emit('updated')
        return
      }
    } catch {
      // keep trying until the limit below
    }
    if (attempts >= 30) {
      clearInterval(timer)
      outcome.value = 'timeout'
    }
  }, 3000)
}
onUnmounted(() => clearInterval(timer))

const action = (name, path, body) =>
  call(name, async () => {
    await apiClient.post(`${url.value}/${path}/`, body)
    emit('updated')
  })
</script>

<template>
  <li class="rounded-xl border border-border-subtle bg-surface p-4" :data-fee-invoice="invoice.number">
    <div class="flex flex-wrap items-start justify-between gap-2">
      <div>
        <p class="font-semibold text-foreground">
          {{ month }} <span class="text-sm font-normal text-foreground-subtle">· {{ invoice.number }}</span>
        </p>
        <p v-if="mode === 'platform'" class="text-sm text-foreground-secondary">{{ invoice.owner_name }}</p>
        <p class="text-sm text-foreground-muted">
          {{ kes(invoice.amount) }} · paid {{ kes(invoice.amount_paid) }} · due {{ invoice.due_date }}
        </p>
      </div>
      <div class="text-right">
        <span class="rounded-full px-2 py-0.5 text-xs font-semibold" :class="STATUS[invoice.status]?.[1]">
          {{ STATUS[invoice.status]?.[0] || invoice.status }}
        </span>
        <p v-if="payable" class="mt-1 font-display text-lg font-bold text-accent">{{ kes(invoice.balance_due) }}</p>
      </div>
    </div>

    <p v-if="invoice.status === 'overdue' && !invoice.keep_listed" class="mt-2 text-xs text-danger">
      {{ mode === 'owner' ? 'Your cars are' : "This owner's cars are" }} hidden from the fleet until this is paid.
    </p>

    <button class="mt-2 text-xs font-semibold text-accent hover:text-accent-strong" @click="open = !open">
      {{ open ? 'Hide trips' : `Show ${invoice.lines.length} trip${invoice.lines.length === 1 ? '' : 's'}` }}
    </button>
    <table v-if="open" class="mt-2 w-full text-left text-xs">
      <thead class="text-foreground-subtle">
        <tr>
          <th class="py-1">Booking</th>
          <th>Ended</th>
          <th class="text-right">Fare</th>
          <th class="text-right">Fee</th>
          <th class="text-right">Protection</th>
        </tr>
      </thead>
      <tbody class="divide-y divide-border-subtle text-foreground-secondary">
        <tr v-for="line in invoice.lines" :key="line.booking_id">
          <td class="py-1">{{ bookingRef(line.booking_id) }} {{ line.vehicle_name }}</td>
          <td>{{ line.end_date }}</td>
          <td class="text-right">{{ kes(line.fare) }}</td>
          <td class="text-right">{{ kes(line.fee_amount) }} ({{ Number(line.fee_percent) }}%)</td>
          <td class="text-right">{{ kes(line.protection_plan_amount) }}</td>
        </tr>
      </tbody>
    </table>

    <!-- Owner: pay by M-Pesa prompt -->
    <div v-if="mode === 'owner' && payable" class="mt-3 space-y-2 rounded-lg border border-border bg-page p-3">
      <p class="text-xs text-foreground-muted">You'll get an M-Pesa PIN prompt on this phone.</p>
      <div class="grid gap-2 sm:grid-cols-2">
        <PhoneInput v-model="phone" />
        <input
          v-model="amount"
          type="number"
          min="1"
          :placeholder="`Amount (default ${kes(invoice.balance_due)})`"
          aria-label="Amount (KES)"
          class="w-full rounded-md border border-border bg-surface-2 px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
        />
      </div>
      <button
        :disabled="!!busy || !phone || outcome === 'waiting'"
        class="rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-60"
        @click="pay"
      >
        {{ busy === 'pay' ? 'Sending prompt...' : 'Pay with M-Pesa' }}
      </button>
      <p v-if="outcome === 'waiting'" class="text-xs text-foreground-secondary">Check your phone and enter your PIN.</p>
      <p v-else-if="outcome === 'successful'" class="text-xs font-semibold text-success">
        Payment received. Thank you!
      </p>
      <p v-else-if="outcome === 'failed'" class="text-xs text-danger">The payment didn't go through. Try again.</p>
      <p v-else-if="outcome === 'timeout'" class="text-xs text-foreground-muted">
        No answer yet - if you paid, this updates shortly.
      </p>
    </div>

    <!-- Platform admin -->
    <div v-if="mode === 'platform' && invoice.status !== 'cancelled'" class="mt-3 flex flex-wrap items-center gap-2">
      <template v-if="payable">
        <input
          v-model="amount"
          type="number"
          min="1"
          step="0.01"
          :placeholder="kes(invoice.balance_due)"
          aria-label="Amount received (KES)"
          class="w-32 rounded-md border border-border bg-page px-2 py-1 text-xs text-foreground"
        />
        <input
          v-model="reference"
          placeholder="Reference"
          aria-label="Payment reference"
          class="w-32 rounded-md border border-border bg-page px-2 py-1 text-xs text-foreground"
        />
        <button
          :disabled="!!busy"
          class="rounded-md bg-accent-bg px-2.5 py-1 text-xs font-semibold text-on-accent disabled:opacity-50"
          @click="action('record', 'record-payment', { amount: amount || invoice.balance_due, reference })"
        >
          Record payment
        </button>
        <button
          :disabled="!!busy"
          class="rounded-md border border-border px-2.5 py-1 text-xs font-semibold text-foreground-secondary hover:text-accent"
          @click="action('remind', 'remind', {})"
        >
          {{ busy === 'remind' ? 'Sending...' : 'Send reminder' }}
        </button>
      </template>
      <label v-if="invoice.status === 'overdue'" class="flex items-center gap-1 text-xs text-foreground-secondary">
        <input
          type="checkbox"
          :checked="invoice.keep_listed"
          @change="action('keep', 'keep-listed', { keep_listed: $event.target.checked })"
        />
        Keep cars listed
      </label>
      <button
        v-if="invoice.status !== 'paid'"
        :disabled="!!busy"
        class="rounded-md border border-danger-border px-2.5 py-1 text-xs font-semibold text-danger disabled:opacity-50"
        @click="action('cancel', 'cancel', {})"
      >
        Cancel
      </button>
    </div>

    <p v-if="error" class="mt-2 text-xs text-danger">{{ error }}</p>
  </li>
</template>
