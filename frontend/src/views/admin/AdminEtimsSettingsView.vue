<script setup>
// Admin > KRA eTIMS: the platform superadmin enters SilverLake's KRA PIN and the OSCU device KRA
// approved, initializes it once, then switches invoice sending on. Below that, every invoice sent
// to KRA, with Retry for failures. The communication key KRA issues is never shown.
// See payments/etims_views.py and payments/etims.py.
import { computed, onMounted, reactive, ref } from 'vue'

import apiClient from '../../api/client'

const loading = ref(true)
const loadError = ref('')
const saving = ref(false)
const saved = ref(false)
const errors = ref({})
const state = ref(null)
const confirmReset = ref(false)
const initializing = ref(false)
const toggling = ref(false)

const form = reactive({
  environment: 'sandbox',
  kra_pin: '',
  branch_id: '00',
  device_serial: '',
  tax_type: 'B',
  item_class_code: '',
})

const invoices = ref([])
const invoiceFilter = ref('')
const invoicesLoading = ref(false)
const busyInvoice = ref(null)

function apply(data) {
  state.value = data
  Object.assign(form, {
    environment: data.environment,
    kra_pin: data.kra_pin,
    branch_id: data.branch_id,
    device_serial: data.device_serial,
    tax_type: data.tax_type,
    item_class_code: data.item_class_code,
  })
}

function firstError(err, fallback) {
  const data = err.response?.data
  if (data && typeof data === 'object' && !data.detail) return data
  return { detail: data?.detail || fallback }
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const { data } = await apiClient.get('/admin/etims/')
    apply(data)
    loadInvoices()
  } catch {
    loadError.value = 'Could not load the eTIMS settings.'
  } finally {
    loading.value = false
  }
}

async function loadInvoices() {
  invoicesLoading.value = true
  try {
    const params = invoiceFilter.value ? { status: invoiceFilter.value } : {}
    const { data } = await apiClient.get('/admin/etims/invoices/', { params })
    invoices.value = data.results
  } catch {
    invoices.value = []
  } finally {
    invoicesLoading.value = false
  }
}

async function save() {
  saving.value = true
  saved.value = false
  errors.value = {}
  try {
    const { data } = await apiClient.patch('/admin/etims/', { ...form, reset_device: confirmReset.value })
    apply(data)
    confirmReset.value = false
    saved.value = true
    setTimeout(() => (saved.value = false), 2500)
  } catch (err) {
    errors.value = firstError(err, 'Could not save these settings.')
  } finally {
    saving.value = false
  }
}

async function initialize() {
  initializing.value = true
  errors.value = {}
  try {
    const { data } = await apiClient.post('/admin/etims/initialize/')
    apply(data)
  } catch (err) {
    if (err.response?.data?.environment) apply(err.response.data)
    errors.value = { detail: err.response?.data?.detail || 'Could not reach KRA.' }
  } finally {
    initializing.value = false
  }
}

async function setEnabled(value) {
  toggling.value = true
  errors.value = {}
  try {
    const { data } = await apiClient.patch('/admin/etims/', { is_enabled: value })
    state.value = data
  } catch (err) {
    errors.value = firstError(err, 'Could not change this.')
  } finally {
    toggling.value = false
  }
}

async function invoiceAction(invoice, action) {
  busyInvoice.value = invoice.id
  try {
    await apiClient.post(`/admin/etims/invoices/${invoice.id}/${action}/`)
    const { data } = await apiClient.get('/admin/etims/')
    state.value = data
    await loadInvoices()
  } finally {
    busyInvoice.value = null
  }
}

function setFilter(value) {
  invoiceFilter.value = value
  loadInvoices()
}

const statusLine = computed(() => {
  const s = state.value
  if (!s) return ''
  const where = s.environment === 'production' ? 'KRA (live)' : 'the KRA sandbox'
  if (s.sending) return `Sending SilverLake's invoices to ${where}.`
  if (s.is_initialized && !s.items_registered) return 'The device is initialized, but the items are not registered yet.'
  if (s.is_initialized) return 'The device is initialized. Switch sending on below.'
  if (s.kra_pin && s.device_serial) return 'Details saved. Initialize the device next.'
  return 'Not set up. Enter the details from your KRA eTIMS approval below.'
})

const filters = computed(() => {
  const c = state.value?.counts || {}
  return [
    { value: '', label: 'All' },
    { value: 'needs_review', label: `Needs checking (${c.needs_review || 0})` },
    { value: 'failed', label: `Failed (${c.failed || 0})` },
    { value: 'pending', label: `Waiting (${c.pending || 0})` },
    { value: 'sent', label: `Sent (${c.sent || 0})` },
  ]
})

const statusClass = {
  sent: 'bg-emerald-500/10 text-success',
  pending: 'bg-surface-2 text-foreground-muted',
  failed: 'bg-amber-500/10 text-warning',
  needs_review: 'bg-red-500/10 text-danger',
}

function formatKES(value) {
  return `KES ${Number(value || 0).toLocaleString('en-KE', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

const inputClass =
  'mt-1 w-full rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none disabled:opacity-60'

onMounted(load)
</script>

<template>
  <div>
    <h1 class="font-display text-2xl font-bold text-foreground">KRA eTIMS</h1>
    <p class="mt-1 max-w-2xl text-sm text-foreground-muted">
      Sends SilverLake's tax invoices to KRA: bookings whose payment SilverLake collects, and the platform fees owners
      pay. Bookings paid straight to an owner are the owner's own sales, so the owner issues those.
    </p>

    <p v-if="loading" class="mt-6 text-center text-foreground-muted">Loading...</p>
    <p v-else-if="loadError" class="mt-6 text-center text-danger">{{ loadError }}</p>

    <template v-else>
      <div
        class="mt-6 max-w-2xl rounded-xl border p-4 text-sm"
        :class="
          state.sending
            ? 'border-emerald-500/40 bg-emerald-500/10 text-success'
            : 'border-border-subtle bg-surface text-foreground-secondary'
        "
        data-testid="etims-status"
      >
        <p class="font-semibold">{{ statusLine }}</p>
        <p v-if="state.live_since" class="mt-1 text-xs">
          Sales paid from {{ new Date(state.live_since).toLocaleString() }} are reported. Earlier ones are not.
        </p>
        <p v-if="state.last_error" class="mt-1 text-xs text-danger">{{ state.last_error }}</p>
        <p v-if="state.counts.needs_review || state.counts.failed" class="mt-1 text-xs text-danger">
          {{ state.counts.needs_review }} need checking · {{ state.counts.failed }} failed and will retry. See the list
          below.
        </p>
      </div>

      <p v-if="errors.detail" class="mt-4 max-w-2xl rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">
        {{ errors.detail }}
      </p>

      <form class="mt-6 max-w-2xl space-y-6" @submit.prevent="save">
        <section class="rounded-xl border border-border-subtle bg-surface p-6">
          <h2 class="font-semibold text-foreground">KRA details</h2>
          <p class="mt-1 text-xs text-foreground-subtle">
            From KRA's approval of SilverLake's OSCU service request on the eTIMS portal.
          </p>

          <div class="mt-4 grid gap-4 sm:grid-cols-2">
            <label class="block text-sm text-foreground-secondary">
              Environment
              <select v-model="form.environment" :class="inputClass">
                <option value="sandbox">Sandbox (testing)</option>
                <option value="production">Production (real tax invoices)</option>
              </select>
              <span v-if="errors.environment" class="text-xs text-danger">{{ errors.environment }}</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              SilverLake's KRA PIN
              <input v-model="form.kra_pin" placeholder="e.g. P051234567X" maxlength="11" :class="inputClass" />
              <span v-if="errors.kra_pin" class="text-xs text-danger">{{ errors.kra_pin }}</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Branch ID
              <input v-model="form.branch_id" inputmode="numeric" maxlength="2" :class="inputClass" />
              <span v-if="errors.branch_id" class="text-xs text-danger">{{ errors.branch_id }}</span>
              <span v-else class="text-xs text-foreground-subtle">00 is the head office.</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Device serial number
              <input v-model="form.device_serial" autocomplete="off" :class="inputClass" />
              <span v-if="errors.device_serial" class="text-xs text-danger">{{ errors.device_serial }}</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Tax type
              <select v-model="form.tax_type" :class="inputClass">
                <option v-for="t in state.tax_types" :key="t.value" :value="t.value">{{ t.label }}</option>
              </select>
              <span v-if="errors.tax_type" class="text-xs text-danger">{{ errors.tax_type }}</span>
              <span v-else class="text-xs text-foreground-subtle">B if SilverLake is VAT registered, D if not.</span>
            </label>
            <label class="block text-sm text-foreground-secondary">
              Item classification code
              <input v-model="form.item_class_code" inputmode="numeric" maxlength="10" :class="inputClass" />
              <span v-if="errors.item_class_code" class="text-xs text-danger">{{ errors.item_class_code }}</span>
              <span v-else class="text-xs text-foreground-subtle">KRA's code for vehicle rental.</span>
            </label>
          </div>

          <div v-if="errors.device" class="mt-4 rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">
            <p>{{ errors.device }}</p>
            <label class="mt-2 flex items-center gap-2">
              <input v-model="confirmReset" type="checkbox" />
              Yes, change the device
            </label>
          </div>
        </section>

        <button
          type="submit"
          :disabled="saving"
          class="rounded-md bg-accent-bg px-5 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
        >
          {{ saving ? 'Saving...' : saved ? 'Saved!' : 'Save details' }}
        </button>
      </form>

      <section class="mt-6 max-w-2xl rounded-xl border border-border-subtle bg-surface p-6">
        <h2 class="font-semibold text-foreground">Connect and switch on</h2>

        <div class="mt-4">
          <p class="text-sm text-foreground-secondary">1. Initialize the device</p>
          <p class="text-xs text-foreground-subtle">
            KRA activates the device and sends its communication key, which signs every invoice. KRA sends the key only
            once, so it's saved encrypted and never shown.
          </p>
          <p v-if="state.is_initialized" class="mt-2 text-sm text-success" data-testid="etims-device">
            Initialized {{ new Date(state.initialized_at).toLocaleString() }} · Control unit {{ state.sdc_id || '-' }}
            <template v-if="state.mrc_no"> · MRC {{ state.mrc_no }}</template>
          </p>
          <button
            v-else
            :disabled="initializing || !state.kra_pin || !state.device_serial"
            class="mt-2 rounded-md border border-accent-border-strong px-4 py-2 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent disabled:opacity-60"
            @click="initialize"
          >
            {{ initializing ? 'Contacting KRA...' : 'Initialize device' }}
          </button>
        </div>

        <div class="mt-5 border-t border-border-subtle pt-5">
          <p class="text-sm text-foreground-secondary">2. Send invoices to KRA</p>
          <p class="text-xs text-foreground-subtle">
            Once on, each sale is sent a minute or two after it's fully paid, and each refund sends a credit note. If
            KRA is down, the app keeps retrying; payments are never held up.
          </p>
          <p v-if="errors.is_enabled" class="mt-1 text-sm text-danger">{{ errors.is_enabled }}</p>
          <button
            v-if="!state.is_enabled"
            :disabled="toggling || !state.is_initialized"
            class="mt-2 rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover disabled:opacity-60"
            @click="setEnabled(true)"
          >
            {{ toggling ? 'Switching on...' : 'Start sending' }}
          </button>
          <button
            v-else
            :disabled="toggling"
            class="mt-2 rounded-md border border-danger-border px-4 py-2 text-sm font-semibold text-danger transition hover:bg-red-500 hover:text-foreground disabled:opacity-60"
            @click="setEnabled(false)"
          >
            {{ toggling ? 'Pausing...' : 'Pause sending' }}
          </button>
        </div>
      </section>

      <section class="mt-8">
        <h2 class="font-semibold text-foreground">Invoices sent to KRA</h2>
        <div class="mt-3 flex flex-wrap gap-2">
          <button
            v-for="f in filters"
            :key="f.value"
            class="rounded-full border px-3 py-1 text-xs font-semibold transition"
            :class="
              invoiceFilter === f.value
                ? 'border-accent-border-strong bg-accent-bg text-on-accent'
                : 'border-border text-foreground-secondary hover:border-accent-border'
            "
            @click="setFilter(f.value)"
          >
            {{ f.label }}
          </button>
        </div>

        <p v-if="invoicesLoading" class="mt-4 text-sm text-foreground-muted">Loading...</p>
        <p v-else-if="!invoices.length" class="mt-4 text-sm text-foreground-muted">No invoices here yet.</p>
        <div v-else class="mt-4 overflow-x-auto rounded-xl border border-border-subtle">
          <table class="w-full min-w-[720px] text-left text-sm">
            <thead class="bg-surface-2 text-xs uppercase tracking-wide text-foreground-muted">
              <tr>
                <th class="px-4 py-3">No.</th>
                <th class="px-4 py-3">For</th>
                <th class="px-4 py-3">Customer</th>
                <th class="px-4 py-3 text-right">Amount</th>
                <th class="px-4 py-3">Status</th>
                <th class="px-4 py-3"></th>
              </tr>
            </thead>
            <tbody class="divide-y divide-border-subtle">
              <tr v-for="inv in invoices" :key="inv.id" class="align-top">
                <td class="px-4 py-3 font-mono text-xs">{{ inv.invoice_no }}</td>
                <td class="px-4 py-3">
                  <div class="whitespace-nowrap text-foreground">{{ inv.source }}</div>
                  <div class="text-xs text-foreground-subtle">{{ inv.kind_label }}</div>
                </td>
                <td class="px-4 py-3">
                  <div class="text-foreground">{{ inv.customer_name || '-' }}</div>
                  <div v-if="inv.customer_pin" class="text-xs text-foreground-subtle">PIN {{ inv.customer_pin }}</div>
                </td>
                <td class="whitespace-nowrap px-4 py-3 text-right">
                  <div class="text-foreground">{{ formatKES(inv.amount) }}</div>
                  <div v-if="Number(inv.tax_amount) > 0" class="text-xs text-foreground-subtle">
                    VAT {{ formatKES(inv.tax_amount) }}
                  </div>
                </td>
                <td class="max-w-xs px-4 py-3">
                  <span class="rounded-full px-2 py-0.5 text-xs font-semibold" :class="statusClass[inv.status]">
                    {{ inv.status_label }}
                  </span>
                  <a
                    v-if="inv.verify_url"
                    :href="inv.verify_url"
                    target="_blank"
                    rel="noopener"
                    class="mt-1 block font-mono text-xs text-accent hover:underline"
                    >{{ inv.receipt_no }}</a
                  >
                  <p v-if="inv.last_error" class="mt-1 text-xs text-foreground-muted">{{ inv.last_error }}</p>
                </td>
                <td class="whitespace-nowrap px-4 py-3 text-right">
                  <template v-if="inv.status !== 'sent'">
                    <button
                      :disabled="busyInvoice === inv.id"
                      class="text-xs font-semibold text-accent hover:underline disabled:opacity-60"
                      @click="invoiceAction(inv, 'retry')"
                    >
                      Retry
                    </button>
                    <button
                      v-if="inv.status === 'needs_review'"
                      :disabled="busyInvoice === inv.id"
                      class="ml-3 text-xs font-semibold text-foreground-secondary hover:underline disabled:opacity-60"
                      title="Use this once you've seen the invoice on the KRA eTIMS portal"
                      @click="invoiceAction(inv, 'mark_checked')"
                    >
                      KRA has it
                    </button>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>
  </div>
</template>
