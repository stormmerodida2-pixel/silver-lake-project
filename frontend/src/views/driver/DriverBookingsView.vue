<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

import apiClient from '../../api/client'
import ConditionReportModal from '../../components/ConditionReportModal.vue'
import BookingPaymentCollector from '../../components/driver/BookingPaymentCollector.vue'
import WalkUpBookingModal from '../../components/driver/WalkUpBookingModal.vue'
import { useDriverPortalStore } from '../../stores/driverPortal'
import { confirmDialog } from '../../utils/dialogs'
import { formatDateRange } from '../../utils/format'

const driverPortal = useDriverPortalStore()

const statusLabels = {
  pending: 'Pending',
  confirmed: 'Confirmed',
  ongoing: 'Ongoing',
  completed: 'Completed',
  cancelled: 'Cancelled',
}
const statusClasses = {
  pending: 'bg-accent-bg/10 text-accent',
  confirmed: 'bg-brand-blue-500/10 text-brand-blue-400',
  ongoing: 'bg-brand-blue-500/10 text-brand-blue-400',
  completed: 'bg-emerald-500/10 text-success',
  cancelled: 'bg-red-500/10 text-danger',
}

const acknowledgingId = ref(null)

async function acknowledgeBooking(booking) {
  acknowledgingId.value = booking.id
  try {
    const { data } = await apiClient.post(`/driver/bookings/${booking.id}/acknowledge/`)
    Object.assign(booking, data)
  } catch {
    driverPortal.bookingsError = 'Could not acknowledge this booking.'
  } finally {
    acknowledgingId.value = null
  }
}

// ── Acknowledgment deadline countdown ────────────────────────────────────────
// Ticks every minute purely to keep the countdown text fresh - the list itself only reloads
// on an explicit action, and per-second precision isn't needed for a multi-hour deadline.
const now = ref(Date.now())
let ackClockIntervalId = null

function ackDeadlineInfo(booking) {
  if (booking.driver_acknowledged_at || !booking.acknowledgment_deadline) return null
  const diffMs = new Date(booking.acknowledgment_deadline).getTime() - now.value
  const overdue = diffMs < 0
  const totalMinutes = Math.round(Math.abs(diffMs) / 60000)
  const hours = Math.floor(totalMinutes / 60)
  const minutes = totalMinutes % 60
  const timeStr = hours ? `${hours}h ${minutes}m` : `${minutes}m`
  return {
    label: overdue ? `Overdue by ${timeStr}` : `Acknowledge within ${timeStr}`,
    urgent: overdue || diffMs < 15 * 60000,
  }
}

const completingId = ref(null)

async function completeBooking(booking) {
  if (!(await confirmDialog(`Mark the trip for ${booking.customer_name} as completed?`))) return
  completingId.value = booking.id
  try {
    const { data } = await apiClient.post(`/driver/bookings/${booking.id}/complete/`)
    Object.assign(booking, data)
  } catch (err) {
    driverPortal.bookingsError = err.response?.data?.detail || 'Could not complete this trip.'
  } finally {
    completingId.value = null
  }
}

// ── Start / End trip (separate from payment - confirms what actually happened) ──────────────
const startingId = ref(null)
const endingId = ref(null)

async function startTrip(booking) {
  startingId.value = booking.id
  try {
    const { data } = await apiClient.post(`/driver/bookings/${booking.id}/start-trip/`)
    Object.assign(booking, data)
  } catch (err) {
    driverPortal.bookingsError = err.response?.data?.detail || 'Could not start this trip.'
  } finally {
    startingId.value = null
  }
}

async function endTrip(booking) {
  if (!(await confirmDialog(`Confirm the vehicle has been returned for ${booking.customer_name}'s trip?`))) return
  endingId.value = booking.id
  try {
    const { data } = await apiClient.post(`/driver/bookings/${booking.id}/end-trip/`)
    Object.assign(booking, data)
  } catch (err) {
    driverPortal.bookingsError = err.response?.data?.detail || 'Could not end this trip.'
  } finally {
    endingId.value = null
  }
}

// ── Condition report (optional - never blocks Start/End Trip) ───────────────────────────────
const showConditionModal = ref(false)
const conditionModal = ref(null)
const conditionBookingId = ref(null)
const conditionReportType = ref('pickup')

function openConditionModal(booking, reportType) {
  conditionBookingId.value = booking.id
  conditionReportType.value = reportType
  conditionModal.value.open()
  showConditionModal.value = true
}

const conditionEndpoint = computed(() => `/driver/bookings/${conditionBookingId.value}/condition-reports/`)

// ── Live location sharing ────────────────────────────────────────────────────
// Reported from the driver's own browser via the Geolocation API - only works while this tab
// stays open, there's no background/native tracking. Only one trip can share at a time.
const LOCATION_INTERVAL_MS = 30000
const sharingBookingId = ref(null)
let locationIntervalId = null

function isTripCurrentlyActive(booking) {
  if (!['confirmed', 'ongoing'].includes(booking.status)) return false
  const today = new Date().toISOString().slice(0, 10)
  return booking.start_date <= today && today <= booking.end_date
}

function reportPosition(bookingId) {
  if (!navigator.geolocation) return
  navigator.geolocation.getCurrentPosition(
    (position) => {
      apiClient
        .post(`/driver/bookings/${bookingId}/location/`, {
          lat: position.coords.latitude,
          lng: position.coords.longitude,
        })
        .catch(() => {
          // Silently retry on the next interval tick - a single dropped update isn't worth
          // interrupting the driver over.
        })
    },
    () => {
      driverPortal.bookingsError = 'Could not read your location. Check your browser location permission.'
      stopSharingLocation()
    },
  )
}

function startSharingLocation(booking) {
  if (!navigator.geolocation) {
    driverPortal.bookingsError = 'Location sharing is not supported in this browser.'
    return
  }
  stopSharingLocation()
  sharingBookingId.value = booking.id
  reportPosition(booking.id)
  locationIntervalId = setInterval(() => reportPosition(booking.id), LOCATION_INTERVAL_MS)
}

function stopSharingLocation() {
  if (locationIntervalId) {
    clearInterval(locationIntervalId)
    locationIntervalId = null
  }
  sharingBookingId.value = null
}

function toggleSharingLocation(booking) {
  if (sharingBookingId.value === booking.id) {
    stopSharingLocation()
  } else {
    startSharingLocation(booking)
  }
}

// ── "I'm arriving" notification ──────────────────────────────────────────────
// A manual one-tap signal rather than automatic GPS proximity detection - the app has no pickup
// coordinates to measure distance against, and the driver's own judgment of "I'm close" is more
// reliable anyway. The backend enforces a cooldown so a double-tap doesn't spam the customer.
const notifyingArrivingId = ref(null)

async function notifyArriving(booking) {
  notifyingArrivingId.value = booking.id
  driverPortal.bookingsError = ''
  try {
    await apiClient.post(`/driver/bookings/${booking.id}/notify-arriving/`)
  } catch (err) {
    driverPortal.bookingsError = err.response?.data?.detail || 'Could not notify the customer.'
  } finally {
    notifyingArrivingId.value = null
  }
}

onUnmounted(() => {
  stopSharingLocation()
  clearInterval(ackClockIntervalId)
})

onMounted(() => {
  ackClockIntervalId = setInterval(() => {
    now.value = Date.now()
  }, 60000)
})

// ── Walk-up client booking ───────────────────────────────────────────────────
const showOnsiteModal = ref(false)
const onsiteModal = ref(null)

function openOnsiteModal() {
  onsiteModal.value.open()
  showOnsiteModal.value = true
}
</script>

<template>
  <div>
    <section>
      <h2 class="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-accent">
        <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            d="M8 3v4M16 3v4M4 9h16M5 6h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z"
          />
        </svg>
        My Bookings
      </h2>
      <p class="mt-1 text-xs text-foreground-subtle">
        Trips customers have booked with you online - approve a new one to let us know you've seen it.
      </p>

      <p v-if="driverPortal.bookingsError" class="mt-3 rounded-lg bg-red-500/10 px-4 py-3 text-sm text-danger">
        {{ driverPortal.bookingsError }}
      </p>

      <div class="mt-3 space-y-3">
        <div
          v-for="booking in driverPortal.bookings"
          :key="booking.id"
          class="rounded-xl border p-4 transition"
          :class="
            !booking.driver_acknowledged_at
              ? 'border-accent-border-strong bg-surface'
              : 'border-border-subtle bg-surface hover:border-border'
          "
        >
          <div class="flex items-start justify-between gap-3">
            <div>
              <p class="font-semibold text-foreground">{{ booking.customer_name }}</p>
              <p class="text-xs text-foreground-muted">
                {{ booking.vehicle_name }} &middot; {{ formatDateRange(booking.start_date, booking.end_date) }}
              </p>
              <p class="text-xs text-foreground-subtle">
                {{ booking.pickup_location }}
                <a
                  v-if="booking.pickup_lat && booking.pickup_lng"
                  :href="`https://www.openstreetmap.org/?mlat=${booking.pickup_lat}&mlon=${booking.pickup_lng}#map=17/${booking.pickup_lat}/${booking.pickup_lng}`"
                  target="_blank"
                  rel="noopener"
                  class="ml-1 text-brand-blue-400 hover:underline"
                >Open in Maps</a>
              </p>
              <div v-if="booking.status === 'completed' && booking.review" class="mt-1.5 flex items-center gap-1">
                <span class="text-sm leading-none text-accent">
                  <span v-for="n in 5" :key="n">{{ n <= booking.review.rating ? '★' : '☆' }}</span>
                </span>
                <span class="text-xs text-foreground-subtle">customer rating</span>
              </div>
              <p
                v-if="booking.status === 'completed' && booking.review?.comment"
                class="mt-1 max-w-sm text-xs italic text-foreground-muted"
              >
                “{{ booking.review.comment }}”
              </p>
            </div>
            <span
              class="shrink-0 rounded-full px-2.5 py-0.5 text-xs font-semibold"
              :class="statusClasses[booking.status]"
            >
              {{ statusLabels[booking.status] || booking.status }}
            </span>
          </div>
          <div class="mt-3 flex flex-wrap items-center gap-2">
            <span v-if="booking.driver_acknowledged_at" class="mr-auto text-xs font-semibold text-success">
              Acknowledged
            </span>
            <template v-else>
              <div class="mr-auto flex flex-col items-start gap-1">
                <button
                  :disabled="acknowledgingId === booking.id"
                  class="rounded-md bg-accent-bg px-3 py-1.5 text-xs font-semibold text-on-accent hover:bg-accent-bg-hover disabled:opacity-50"
                  @click="acknowledgeBooking(booking)"
                >
                  {{ acknowledgingId === booking.id ? 'Approving...' : 'Approve' }}
                </button>
                <span
                  v-if="ackDeadlineInfo(booking)"
                  class="text-xs font-semibold"
                  :class="ackDeadlineInfo(booking).urgent ? 'text-danger' : 'text-foreground-muted'"
                >
                  {{ ackDeadlineInfo(booking).label }}
                </span>
              </div>
            </template>

            <button
              v-if="booking.status === 'confirmed'"
              :disabled="startingId === booking.id"
              class="rounded-md border border-border px-3 py-1.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
              @click="startTrip(booking)"
            >
              {{ startingId === booking.id ? 'Starting...' : 'Start Trip' }}
            </button>
            <button
              v-if="['confirmed', 'ongoing'].includes(booking.status)"
              class="rounded-md border border-border-subtle px-3 py-1.5 text-xs font-semibold text-foreground-subtle hover:border-accent-border hover:text-accent"
              @click="openConditionModal(booking, 'pickup')"
            >
              + Pickup Condition
            </button>

            <button
              v-if="['confirmed', 'ongoing'].includes(booking.status) && !booking.trip_ended_at"
              :disabled="endingId === booking.id"
              class="rounded-md border border-border px-3 py-1.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
              @click="endTrip(booking)"
            >
              {{ endingId === booking.id ? 'Ending...' : 'End Trip' }}
            </button>
            <button
              v-if="['confirmed', 'ongoing', 'completed'].includes(booking.status)"
              class="rounded-md border border-border-subtle px-3 py-1.5 text-xs font-semibold text-foreground-subtle hover:border-accent-border hover:text-accent"
              @click="openConditionModal(booking, 'return')"
            >
              + Return Condition
            </button>

            <button
              v-if="['confirmed', 'ongoing'].includes(booking.status)"
              :disabled="completingId === booking.id"
              class="rounded-md border border-border px-3 py-1.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
              @click="completeBooking(booking)"
            >
              {{ completingId === booking.id ? 'Completing...' : 'Complete Trip' }}
            </button>

            <button
              v-if="isTripCurrentlyActive(booking)"
              class="rounded-md px-3 py-1.5 text-xs font-semibold"
              :class="
                sharingBookingId === booking.id
                  ? 'bg-emerald-500/10 text-success border border-emerald-500/40'
                  : 'border border-border text-foreground-secondary hover:border-accent-border hover:text-accent'
              "
              @click="toggleSharingLocation(booking)"
            >
              {{ sharingBookingId === booking.id ? '● Sharing Location' : 'Share My Location' }}
            </button>

            <button
              v-if="isTripCurrentlyActive(booking)"
              :disabled="notifyingArrivingId === booking.id"
              class="rounded-md border border-border px-3 py-1.5 text-xs font-semibold text-foreground-secondary hover:border-accent-border hover:text-accent disabled:opacity-50"
              @click="notifyArriving(booking)"
            >
              {{ notifyingArrivingId === booking.id ? 'Notifying...' : "Notify Customer: I'm Arriving" }}
            </button>
          </div>

          <BookingPaymentCollector :booking="booking" />
        </div>
        <p v-if="!driverPortal.bookingsLoading && !driverPortal.bookings.length" class="text-sm text-foreground-subtle">
          No bookings yet.
        </p>
      </div>
    </section>

    <!-- Walk-up client booking -->
    <section class="mt-10">
      <h2 class="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-accent">
        <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
          <path
            stroke-linecap="round"
            stroke-linejoin="round"
            d="M17 20h5v-2a4 4 0 0 0-3-3.87M9 20H4v-2a4 4 0 0 1 3-3.87m5-2.13a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm7-4a4 4 0 0 1-3 3.87"
          />
        </svg>
        Walk-Up Client
      </h2>
      <div
        class="mt-3 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-border-subtle bg-surface p-4"
      >
        <p class="max-w-md text-xs text-foreground-muted">
          For a client with you right now who doesn't want to register - creates their booking, then lets you collect
          cash, card, or bank transfer for the exact amount they tell you.
        </p>
        <button
          v-if="driverPortal.profile.vehicles.length"
          class="flex shrink-0 items-center gap-2 rounded-lg bg-accent-bg px-3 py-1.5 text-xs font-semibold text-on-accent transition hover:bg-accent-bg-hover"
          @click="openOnsiteModal"
        >
          <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
            <path stroke-linecap="round" stroke-linejoin="round" d="M12 4v16m8-8H4" />
          </svg>
          Book For a Client On-Site
        </button>
      </div>
    </section>

    <WalkUpBookingModal ref="onsiteModal" v-model="showOnsiteModal" />
    <ConditionReportModal
      ref="conditionModal"
      v-model="showConditionModal"
      :endpoint="conditionEndpoint"
      :report-type="conditionReportType"
    />
  </div>
</template>
