<script setup>
// Admin > Platform Fees. A SilverLake admin sees every directly-paid owner's monthly fee invoice
// and can bill a month now; a fleet partner's own staff see and pay only theirs. See
// payments/platform_fee_views.py and components/FeeInvoiceCard.vue.
import { computed, onMounted, ref } from 'vue'

import apiClient from '../../api/client'
import FeeInvoiceCard from '../../components/FeeInvoiceCard.vue'
import { useAuthStore } from '../../stores/auth'

const auth = useAuthStore()
const isPlatform = computed(() => !auth.user?.organization_name)
const invoices = ref([])
const loading = ref(true)
const error = ref('')
const statusFilter = ref('')
const generating = ref(false)
const generateMessage = ref('')
const lastMonth = (() => {
  const d = new Date()
  d.setDate(1)
  d.setMonth(d.getMonth() - 1)
  return d.toISOString().slice(0, 7)
})()
const period = ref(lastMonth)

async function load() {
  loading.value = true
  error.value = ''
  try {
    const { data } = await apiClient.get('/admin/platform-fees/', {
      params: { status: statusFilter.value || undefined },
    })
    invoices.value = data
  } catch {
    error.value = 'Could not load platform fee invoices.'
  } finally {
    loading.value = false
  }
}

async function generate() {
  generating.value = true
  generateMessage.value = ''
  try {
    const { data } = await apiClient.post('/admin/platform-fees/generate/', { period: period.value })
    generateMessage.value = data.created
      ? `Created ${data.created} invoice${data.created === 1 ? '' : 's'} and emailed the owners.`
      : 'Nothing new to bill for that month.'
    load()
  } catch (err) {
    generateMessage.value = err.response?.data?.detail || 'Could not generate invoices.'
  } finally {
    generating.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="max-w-4xl">
    <h1 class="font-display text-2xl font-bold text-foreground">Platform Fees</h1>
    <p class="mt-1 text-sm text-foreground-muted">
      <template v-if="isPlatform">
        Owners who are paid directly get a monthly invoice for SilverLake's fee on their completed trips, on the 1st of
        each month. Overdue owners' cars are hidden from the fleet until they pay.
      </template>
      <template v-else>
        Your customers pay you directly. Each month SilverLake invoices its platform fee on your completed trips - pay
        it here with M-Pesa.
      </template>
    </p>

    <div class="mt-5 flex flex-wrap items-end gap-3">
      <label class="text-sm text-foreground-secondary">
        Status
        <select
          v-model="statusFilter"
          class="mt-1 block rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground"
          @change="load"
        >
          <option value="">All</option>
          <option value="unpaid">Unpaid</option>
          <option value="partly_paid">Partly paid</option>
          <option value="overdue">Overdue</option>
          <option value="paid">Paid</option>
          <option value="cancelled">Cancelled</option>
        </select>
      </label>
      <template v-if="isPlatform && auth.user?.is_superuser">
        <label class="text-sm text-foreground-secondary">
          Month to bill
          <input
            v-model="period"
            type="month"
            class="mt-1 block rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground"
          />
        </label>
        <button
          :disabled="generating"
          class="rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-60"
          @click="generate"
        >
          {{ generating ? 'Billing...' : 'Bill this month now' }}
        </button>
      </template>
    </div>
    <p v-if="generateMessage" class="mt-2 text-sm text-foreground-secondary">{{ generateMessage }}</p>

    <p v-if="loading" class="mt-6 text-foreground-muted">Loading...</p>
    <p v-else-if="error" class="mt-6 text-danger">{{ error }}</p>
    <p v-else-if="!invoices.length" class="mt-6 text-foreground-subtle">No platform fee invoices yet.</p>
    <ul v-else class="mt-6 space-y-3">
      <FeeInvoiceCard
        v-for="invoice in invoices"
        :key="invoice.id"
        :invoice="invoice"
        :mode="isPlatform ? 'platform' : 'owner'"
        endpoint-base="/admin/platform-fees"
        @updated="load"
      />
    </ul>
  </div>
</template>
