<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import apiClient from '../../api/client'
import ConditionReportModal from '../../components/ConditionReportModal.vue'
import CorporateBookingModal from '../../components/admin/CorporateBookingModal.vue'
import DirectBookingModal from '../../components/admin/DirectBookingModal.vue'
import SendInvoiceModal from '../../components/admin/SendInvoiceModal.vue'
import { useAdminList } from '../../composables/useAdminList'
import { useAuthStore } from '../../stores/auth'
import { confirmDialog } from '../../utils/dialogs'
import { formatDateRange } from '../../utils/format'
import { bookingRef } from '../../utils/bookingRef'

const auth = useAuthStore()
const route = useRoute()
// Pre-fills from a ?search= query param so a link from an escalation email/notification
// (see bookings.emails.send_acknowledgment_overdue_staff_notification_email) can land staff
// directly on the specific booking that needs attention, not just the unfiltered list.
// Defaults to 'active' (not a real BookingStatus - see AdminBookingViewSet.get_queryset) so
// completed/cancelled trips from months ago don't clutter the view by default; a ?search= link
// from an escalation email still needs to reach a booking regardless of its status, so that case
// starts on "All statuses" instead.
const filters = reactive({
  search: route.query.search || '',
  status: route.query.search ? '' : 'active',
  service_type: '',
})
const {
  items: bookings,
  nextUrl,
  loading,
  loadingMore,
  error,
  load,
  loadMore,
} = useAdminList('/admin/bookings/', filters)
const { items: driverOptions, load: loadDriverOptions } = useAdminList('/admin/drivers/')
const busyId = ref(null)

// Client invoices (numbered, sent by SMS/email/WhatsApp, payable by M-Pesa prompt) - see
// components/admin/SendInvoiceModal.vue and payments/invoices.py.
const invoiceBooking = ref(null)
const showInvoiceModal = ref(false)
function openInvoices(booking) {
  invoiceBooking.value = booking
  showInvoiceModal.value = true
}

const statusOptions = ['pending', 'confirmed', 'ongoing', 'completed', 'cancelled']

async function changeStatus(booking, newStatus) {
  if (newStatus === booking.status) return

  // Cancelling a booking the driver already acknowledged normally only refunds half of what's
  // been paid - unless the driver was actually the reason it's being cancelled (went
  // unavailable, or delayed without telling anyone), in which case it should be a full refund.
  let driverAtFault = false
  if (newStatus === 'cancelled' && booking.driver_acknowledged_at) {
    driverAtFault = await confirmDialog(
      "The driver already acknowledged this trip, so cancelling it normally only refunds half of what's been paid. " +
        "Was this the driver's fault (went unavailable, or delayed without telling anyone)?",
      { confirmText: "Yes, driver's fault - full refund", cancelText: 'No - standard 50% refund' },
    )
  }

  busyId.value = booking.id
  try {
    const { data } = await apiClient.post(`/admin/bookings/${booking.id}/set-status/`, {
      status: newStatus,
      ...(newStatus === 'cancelled' ? { driver_at_fault: driverAtFault } : {}),
    })
    Object.assign(booking, data)
  } catch (err) {
    error.value = err.response?.data?.detail || 'Could not update booking status.'
  } finally {
    busyId.value = null
  }
}

async function changeDriver(booking, driverId) {
  busyId.value = booking.id
  try {
    const { data } = await apiClient.patch(`/admin/bookings/${booking.id}/`, { driver: driverId || null })
    Object.assign(booking, data)
  } catch (err) {
    error.value = err.response?.data?.detail || 'Could not reassign driver.'
  } finally {
    busyId.value = null
  }
}

function isUnderpaid(booking) {
  return Number(booking.balance_due) > 0 && booking.status !== 'cancelled'
}

function isAwaitingAcknowledgment(booking) {
  return (
    booking.service_type === 'with_driver' &&
    !!booking.driver_name &&
    !booking.driver_acknowledged_at &&
    ['pending', 'confirmed'].includes(booking.status)
  )
}

// A Direct Booking (see DirectBookingModal.vue) hands staff a no-login payment link to share -
// once shared, there's been no visibility into whether the customer actually followed through
// until they either pay or someone thinks to go check. Zero payment recorded is the simplest
// honest signal that the link is still just sitting unopened/unpaid somewhere.
function isAwaitingDirectBookingPayment(booking) {
  return booking.source === 'admin' && Number(booking.amount_paid) === 0 && booking.status !== 'cancelled'
}

function canRemindBalance(booking) {
  return isUnderpaid(booking) && !!booking.driver_name
}

function balanceRemindDisabledReason(booking) {
  if (!booking.last_balance_reminder_at) return null
  const elapsedMs = Date.now() - new Date(booking.last_balance_reminder_at).getTime()
  return elapsedMs < 60 * 60 * 1000 ? 'Reminded recently - please wait before sending another.' : null
}

async function remindBalance(booking) {
  busyId.value = booking.id
  try {
    const { data } = await apiClient.post(`/admin/bookings/${booking.id}/remind_balance/`)
    Object.assign(booking, data)
  } catch (err) {
    error.value = err.response?.data?.detail || 'Could not send a reminder for this booking.'
  } finally {
    busyId.value = null
  }
}

// ── Corporate account bookings ───────────────────────────────────────────────
const showCorpModal = ref(false)
const corpModal = ref(null)
// Corporate account management (create/edit companies) used to have its own top-level nav
// entry - moved here since it's only ever needed alongside creating a corporate booking. Same
// audience as before (platform superadmins only - see AdminCorporateAccountViewSet).
const canManageCorporateAccounts = computed(() => auth.user?.is_superuser && !auth.user?.organization_name)

function openCorpModal() {
  corpModal.value.open()
  showCorpModal.value = true
}

function onCorporateBookingCreated(booking) {
  bookings.value.unshift(booking)
}

// ── Direct bookings (phone/WhatsApp leads, no driver or corporate account yet) ──────────────
const showDirectModal = ref(false)
const directModal = ref(null)

function openDirectModal() {
  directModal.value.open()
  showDirectModal.value = true
}

function onDirectBookingCreated(booking) {
  bookings.value.unshift(booking)
}

const recordingInvoiceId = ref(null)
const invoiceForm = reactive({ amount: '', reference: '' })
const invoiceError = ref('')

function openInvoiceForm(booking) {
  recordingInvoiceId.value = booking.id
  invoiceError.value = ''
  Object.assign(invoiceForm, { amount: '', reference: '' })
}

async function submitInvoicePayment(booking) {
  invoiceError.value = ''
  busyId.value = booking.id
  try {
    const { data } = await apiClient.post(`/admin/bookings/${booking.id}/record-invoice-payment/`, {
      amount: invoiceForm.amount,
      reference: invoiceForm.reference,
    })
    Object.assign(booking, data)
    recordingInvoiceId.value = null
  } catch (err) {
    invoiceError.value = err.response?.data?.detail || 'Could not record this payment.'
  } finally {
    busyId.value = null
  }
}

// ── Condition report (optional - never blocks a status change) ──────────────────────────────
const showConditionModal = ref(false)
const conditionModal = ref(null)
const conditionBookingId = ref(null)
const conditionReportType = ref('pickup')
const conditionEndpoint = computed(() => `/admin/bookings/${conditionBookingId.value}/condition-reports/`)

function openConditionModal(booking, reportType) {
  conditionBookingId.value = booking.id
  conditionReportType.value = reportType
  conditionModal.value.open()
  showConditionModal.value = true
}

const downloadingId = ref(null)
async function downloadReceipt(booking) {
  downloadingId.value = booking.id
  try {
    // Same customer-facing endpoint, not /admin/bookings/ - BookingViewSet.get_queryset()
    // already scopes staff to their own org (or everyone, platform-wide), so no separate
    // admin route is needed for this.
    const response = await apiClient.get(`/bookings/${booking.id}/receipt/`, { responseType: 'blob' })
    const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/pdf' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `SilverLake-Receipt-${booking.id}.pdf`
    link.click()
    window.URL.revokeObjectURL(url)
  } catch {
    error.value = 'Could not download the receipt.'
  } finally {
    downloadingId.value = null
  }
}

// Same no-login receipt link the customer-facing My Bookings page offers - useful here for
// staff sharing a receipt directly with a customer (e.g. re-sending one they lost), not just
// customers sharing their own.
function receiptWhatsAppHref(booking) {
  const url = `${import.meta.env.VITE_API_BASE_URL}/pay/${booking.customer_token}/receipt/`
  return `https://wa.me/?text=${encodeURIComponent(`Here's your SilverLake booking receipt: ${url}`)}`
}

const exportingCsv = ref(false)
async function exportCsv() {
  exportingCsv.value = true
  try {
    // Reuses whatever search/status/service_type filter is currently active, same as the list
    // itself - the export is always "exactly what's on screen right now."
    const params = new URLSearchParams()
    if (filters.search) params.set('search', filters.search)
    if (filters.status) params.set('status', filters.status)
    if (filters.service_type) params.set('service_type', filters.service_type)
    const response = await apiClient.get(`/admin/bookings/export/?${params}`, { responseType: 'blob' })
    const url = window.URL.createObjectURL(new Blob([response.data], { type: 'text/csv' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `SilverLake-Bookings-${new Date().toISOString().slice(0, 10)}.csv`
    link.click()
    window.URL.revokeObjectURL(url)
  } catch {
    error.value = 'Could not export bookings to CSV.'
  } finally {
    exportingCsv.value = false
  }
}

onMounted(() => {
  load()
  loadDriverOptions()
})
</script>

<template>
  <div>
    <h1 class="font-display text-2xl font-bold text-foreground">Manage Bookings</h1>

    <div class="mt-4 flex flex-wrap gap-3">
      <input
        v-model="filters.search"
        type="text"
        placeholder="Search by name, phone, email or booking ref (SL-0042)..."
        class="min-w-64 flex-1 rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground placeholder:text-foreground-subtle focus:border-accent-border focus:outline-none"
      />
      <select
        v-model="filters.status"
        class="rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
      >
        <option value="active">Active (needs attention)</option>
        <option value="">All statuses</option>
        <option v-for="option in statusOptions" :key="option" :value="option">
          {{ option.charAt(0).toUpperCase() + option.slice(1) }}
        </option>
      </select>
      <select
        v-model="filters.service_type"
        class="rounded-md border border-border bg-page px-3 py-2 text-sm text-foreground focus:border-accent-border focus:outline-none"
      >
        <option value="">All service types</option>
        <option value="with_driver">With Driver</option>
        <option value="self_drive">Self Drive</option>
      </select>
      <button
        class="rounded-md bg-accent-bg px-4 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover"
        @click="openDirectModal"
      >
        + Direct Booking
      </button>
      <button
        class="rounded-md border border-accent-border-strong px-4 py-2 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent"
        @click="openCorpModal"
      >
        + Corporate Booking
      </button>
      <RouterLink
        v-if="canManageCorporateAccounts"
        to="/admin/corporate-accounts"
        class="rounded-md border border-border px-4 py-2 text-sm font-semibold text-foreground-secondary transition hover:border-accent-border hover:text-accent"
      >
        Manage Corporate Accounts
      </RouterLink>
      <button
        :disabled="exportingCsv"
        class="rounded-md border border-border px-4 py-2 text-sm font-semibold text-foreground-secondary transition hover:border-accent-border hover:text-accent disabled:opacity-50"
        @click="exportCsv"
      >
        {{ exportingCsv ? 'Exporting...' : 'Export CSV' }}
      </button>
    </div>

    <DirectBookingModal
      ref="directModal"
      v-model="showDirectModal"
      :driver-options="driverOptions"
      @created="onDirectBookingCreated"
    />
    <SendInvoiceModal v-model="showInvoiceModal" :booking="invoiceBooking" @paid="load" />
    <CorporateBookingModal
      ref="corpModal"
      v-model="showCorpModal"
      :driver-options="driverOptions"
      @created="onCorporateBookingCreated"
    />
    <ConditionReportModal
      ref="conditionModal"
      v-model="showConditionModal"
      :endpoint="conditionEndpoint"
      :report-type="conditionReportType"
    />

    <p v-if="loading" class="mt-10 text-center text-foreground-muted">Loading...</p>
    <p v-else-if="error" class="mt-4 text-sm text-danger">{{ error }}</p>

    <div v-if="!loading" class="mt-6 overflow-x-auto rounded-xl border border-border-subtle">
      <table class="w-full text-left text-sm">
        <thead class="bg-surface text-foreground-muted">
          <tr>
            <th class="px-4 py-3">Customer</th>
            <th class="px-4 py-3">Vehicle</th>
            <th class="px-4 py-3">Service</th>
            <th class="px-4 py-3">Dates</th>
            <th class="px-4 py-3">Total</th>
            <th class="px-4 py-3">Paid</th>
            <th class="px-4 py-3">Status</th>
            <th class="px-4 py-3">Trip</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-border-subtle bg-page">
          <tr v-for="booking in bookings" :key="booking.id" :class="booking.needs_attention ? 'bg-red-500/5' : ''">
            <td class="px-4 py-3 text-foreground">
              <div class="font-mono text-xs text-foreground-subtle">{{ bookingRef(booking.id) }}</div>
              {{ booking.customer_name }}
              <div class="text-xs text-foreground-subtle">{{ booking.customer_phone }}</div>
              <span
                v-if="booking.source === 'driver_onsite'"
                class="mt-1 inline-block rounded-full bg-surface-2 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-accent"
              >
                Walk-in
              </span>
              <span
                v-if="booking.corporate_account"
                :title="booking.corporate_account_reference"
                class="mt-1 inline-block rounded-full bg-brand-blue-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-brand-blue-400"
              >
                Corporate: {{ booking.corporate_account_name }}
              </span>
            </td>
            <td class="px-4 py-3 text-foreground-secondary">
              {{ booking.vehicle_name }}
            </td>
            <td class="px-4 py-3 text-foreground-secondary">
              {{ booking.service_type === 'with_driver' ? 'With Driver' : 'Self Drive' }}
              <select
                v-if="booking.service_type === 'with_driver' && auth.user?.is_superuser"
                :value="booking.driver || ''"
                :disabled="busyId === booking.id"
                class="mt-1 block rounded-md border border-border bg-page px-2 py-1 text-xs text-foreground focus:border-accent-border focus:outline-none disabled:opacity-50"
                @change="changeDriver(booking, $event.target.value ? Number($event.target.value) : null)"
              >
                <option value="">No driver assigned</option>
                <option v-for="d in driverOptions" :key="d.id" :value="d.id">{{ d.full_name }}</option>
              </select>
              <div v-else-if="booking.driver_name" class="text-xs text-foreground-subtle">{{ booking.driver_name }}</div>
            </td>
            <td class="px-4 py-3 text-foreground-muted">{{ formatDateRange(booking.start_date, booking.end_date) }}</td>
            <td class="px-4 py-3 text-foreground-secondary">KES {{ Number(booking.total_amount).toLocaleString() }}</td>
            <td class="px-4 py-3 text-foreground-secondary">
              KES {{ Number(booking.amount_paid).toLocaleString() }}
              <div v-if="isUnderpaid(booking)" class="mt-1">
                <div class="text-xs font-semibold text-danger">
                  Balance due: KES {{ Number(booking.balance_due).toLocaleString() }}
                </div>
                <button
                  v-if="booking.status !== 'cancelled'"
                  class="mt-1 rounded-md bg-accent-bg px-2 py-0.5 text-xs font-semibold text-on-accent hover:bg-accent-bg-hover"
                  @click="openInvoices(booking)"
                >
                  Send Invoice
                </button>
                <button
                  v-if="canRemindBalance(booking)"
                  :disabled="busyId === booking.id || !!balanceRemindDisabledReason(booking)"
                  :title="balanceRemindDisabledReason(booking) || ''"
                  class="mt-1 rounded-md border border-border px-2 py-0.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
                  @click="remindBalance(booking)"
                >
                  {{
                    busyId === booking.id
                      ? 'Sending...'
                      : booking.last_balance_reminder_at
                        ? 'Remind Again'
                        : 'Remind Driver'
                  }}
                </button>
                <p v-else-if="!booking.driver_name" class="text-xs text-foreground-subtle">No driver to remind</p>

                <div v-if="booking.corporate_account" class="mt-2">
                  <button
                    v-if="recordingInvoiceId !== booking.id"
                    class="rounded-md border border-brand-blue-500 px-2 py-0.5 text-xs font-semibold text-brand-blue-400 hover:bg-brand-blue-500 hover:text-foreground"
                    @click="openInvoiceForm(booking)"
                  >
                    Record Invoice Payment
                  </button>
                  <div v-else class="space-y-1.5 rounded-md border border-border bg-surface p-2">
                    <input
                      v-model="invoiceForm.amount"
                      type="number"
                      step="0.01"
                      placeholder="Amount (KES)"
                      class="w-full rounded border border-border bg-page px-2 py-1 text-xs text-foreground focus:border-accent-border focus:outline-none"
                    />
                    <input
                      v-model="invoiceForm.reference"
                      type="text"
                      placeholder="Reference (optional)"
                      class="w-full rounded border border-border bg-page px-2 py-1 text-xs text-foreground focus:border-accent-border focus:outline-none"
                    />
                    <p v-if="invoiceError" class="text-xs text-danger">{{ invoiceError }}</p>
                    <div class="flex gap-1.5">
                      <button
                        class="flex-1 rounded border border-border px-2 py-1 text-xs text-foreground-secondary hover:border-slate-500"
                        @click="recordingInvoiceId = null"
                      >
                        Cancel
                      </button>
                      <button
                        :disabled="busyId === booking.id"
                        class="flex-1 rounded bg-accent-bg px-2 py-1 text-xs font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-50"
                        @click="submitInvoicePayment(booking)"
                      >
                        {{ busyId === booking.id ? 'Saving...' : 'Save' }}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
              <button
                v-if="Number(booking.amount_paid) > 0"
                :disabled="downloadingId === booking.id"
                class="mt-1 rounded-md border border-border px-2 py-0.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
                @click="downloadReceipt(booking)"
              >
                {{ downloadingId === booking.id ? 'Downloading...' : 'Receipt' }}
              </button>
              <a
                v-if="Number(booking.amount_paid) > 0"
                :href="receiptWhatsAppHref(booking)"
                target="_blank"
                rel="noopener noreferrer"
                class="mt-1 inline-block rounded-md border border-emerald-500 px-2 py-0.5 text-xs font-semibold text-success hover:bg-emerald-500 hover:text-on-accent"
              >
                Share via WhatsApp
              </a>
            </td>
            <td class="px-4 py-3">
              <select
                :value="booking.status"
                :disabled="busyId === booking.id"
                class="rounded-md border border-border bg-page px-2 py-1 text-xs text-foreground focus:border-accent-border focus:outline-none disabled:opacity-50"
                @change="changeStatus(booking, $event.target.value)"
              >
                <option v-for="option in statusOptions" :key="option" :value="option">
                  {{ option.charAt(0).toUpperCase() + option.slice(1) }}
                </option>
              </select>
            </td>
            <td class="px-4 py-3 text-xs">
              <span
                v-if="booking.needs_attention"
                class="mb-1 inline-block rounded-full bg-red-500/10 px-2 py-0.5 font-semibold text-danger"
              >
                Needs Attention
              </span>
              <span
                v-if="isAwaitingDirectBookingPayment(booking)"
                class="mb-1 inline-block rounded-full bg-accent-bg/10 px-2 py-0.5 font-semibold text-accent"
                title="Created via Direct Booking - the customer hasn't paid anything toward their payment link yet"
              >
                Link Sent, Awaiting Payment
              </span>
              <div v-if="booking.service_type === 'with_driver' && booking.driver_name">
                <div v-if="booking.driver_acknowledged_at" class="text-foreground-subtle">
                  Acknowledged {{ new Date(booking.driver_acknowledged_at).toLocaleString() }}
                </div>
                <span
                  v-else-if="isAwaitingAcknowledgment(booking)"
                  class="inline-block rounded-full bg-accent-bg/10 px-2 py-0.5 font-semibold text-accent"
                  title="The driver hasn't opened/acknowledged this booking on their dashboard yet"
                >
                  Awaiting Acknowledgment
                </span>
              </div>
              <div v-if="booking.trip_started_at" class="text-foreground-subtle">
                Started {{ new Date(booking.trip_started_at).toLocaleDateString() }}
              </div>
              <div v-if="booking.trip_ended_at" class="text-foreground-subtle">
                Ended {{ new Date(booking.trip_ended_at).toLocaleDateString() }}
              </div>
              <div
                v-if="
                  !booking.trip_started_at &&
                  !booking.trip_ended_at &&
                  !booking.needs_attention &&
                  !booking.driver_acknowledged_at &&
                  !isAwaitingAcknowledgment(booking) &&
                  !isAwaitingDirectBookingPayment(booking)
                "
                class="text-foreground-subtle"
              >
                —
              </div>
              <div v-if="['confirmed', 'ongoing', 'completed'].includes(booking.status)" class="mt-1.5 flex gap-1">
                <button
                  class="rounded border border-border-subtle px-1.5 py-0.5 text-foreground-subtle hover:border-accent-border hover:text-accent"
                  @click="openConditionModal(booking, 'pickup')"
                >
                  + Pickup
                </button>
                <button
                  class="rounded border border-border-subtle px-1.5 py-0.5 text-foreground-subtle hover:border-accent-border hover:text-accent"
                  @click="openConditionModal(booking, 'return')"
                >
                  + Return
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="!bookings.length" class="p-6 text-center text-foreground-muted">No bookings yet.</p>
      <div v-if="nextUrl" class="border-t border-border-subtle p-3 text-center">
        <button
          :disabled="loadingMore"
          class="rounded-md border border-border px-4 py-1.5 text-sm font-medium text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
          @click="loadMore"
        >
          {{ loadingMore ? 'Loading...' : 'Load More' }}
        </button>
      </div>
    </div>
  </div>
</template>
