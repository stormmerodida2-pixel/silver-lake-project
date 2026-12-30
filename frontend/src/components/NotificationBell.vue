<script setup>
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { useNotifications } from '../composables/useNotifications'
import {
  disablePushNotifications,
  enablePushNotifications,
  getPushSubscriptionStatus,
} from '../utils/pushNotifications'

const props = defineProps({
  // '/admin/notifications' for the admin dashboard, '/driver/notifications' for the driver
  // portal, '/notifications' for a logged-in client - three separately scoped feeds on the
  // backend (see notifications.views), sharing one per-user mute preference table underneath.
  basePath: { type: String, required: true },
})

const POLL_INTERVAL_MS = 30000

const router = useRouter()
const {
  unreadCount,
  items,
  loading,
  mutedEvents,
  refreshCount,
  loadList,
  markRead,
  markAllRead,
  loadPreferences,
  toggleMute,
} = useNotifications(props.basePath)

const root = ref(null)
const open = ref(false)
const showPreferences = ref(false)
let pollTimer = null

// ── Browser (Web Push) notifications - separate from the per-event mute list below, this is
// whether this device gets pushed to at all. ─────────────────────────────────────────────────
const pushStatus = ref('loading') // 'loading' | 'unsupported' | 'denied' | 'subscribed' | 'unsubscribed'
const pushBusy = ref(false)

async function refreshPushStatus() {
  pushStatus.value = await getPushSubscriptionStatus()
}

async function togglePush() {
  pushBusy.value = true
  try {
    if (pushStatus.value === 'subscribed') {
      await disablePushNotifications()
    } else {
      await enablePushNotifications()
    }
  } catch {
    // Permission denied, unsupported, or the user dismissed the browser prompt - refreshPushStatus
    // below reflects whatever actually happened either way.
  } finally {
    await refreshPushStatus()
    pushBusy.value = false
  }
}

watch(showPreferences, (value) => {
  if (value) refreshPushStatus()
})

const EVENT_LABELS = {
  // Admin dashboard
  driver_acknowledged: 'Driver Acknowledged',
  booking_created: 'New Booking',
  booking_cancelled: 'Booking Cancelled',
  cash_payment_recorded: 'Cash Payment',
  cash_deposit_logged: 'Cash Deposit Logged',
  payment_escalated: 'Payment Needs Attention',
  acknowledgment_overdue: 'Acknowledgment Overdue',
  payment_disputed: 'Payment Disputed',
  dispute_resolved: 'Dispute Resolved',
  driver_away: 'Driver Away',
  vehicle_submission: 'Vehicle Submission',
  driver_application: 'Driver Application',
  support_ticket_created: 'New Support Ticket',
  admin_message: 'Message from SilverLake',
  // Driver portal
  driver_booked: 'New Booking',
  payment_reminder: 'Payment Reminder',
  cash_deposit_reminder: 'Deposit Reminder',
  payout_paid: 'Payout Paid',
  vehicle_submission_approved: 'Vehicle Approved',
  vehicle_submission_rejected: 'Vehicle Rejected',
  // Client account
  booking_confirmed: 'Booking Confirmed',
  booking_unpaid: 'Booking Not Yet Paid',
  driver_assigned: 'Driver Assigned',
  driver_arriving: 'Driver Arriving',
  booking_dates_changed: 'Booking Dates Updated',
  trip_completed: 'Trip Completed',
  payment_recorded: 'Payment Recorded',
  refund_issued: 'Refund Issued',
  referral_credit_earned: 'Referral Credit Earned',
  support_ticket_in_progress: 'Support Ticket In Progress',
  support_ticket_resolved: 'Support Ticket Resolved',
}

// Which events show up in the "manage notifications" panel depends on which bell this is - a
// driver has no use for an "admin_message" toggle, and vice versa. Muting itself is still a
// single per-user preference underneath (see notifications.NotificationPreference) - this is
// only about which toggles this particular bell bothers to show.
const MANAGEABLE_EVENTS_BY_BASE_PATH = {
  '/admin/notifications': [
    'driver_acknowledged',
    'booking_created',
    'booking_cancelled',
    'booking_dates_changed',
    'cash_payment_recorded',
    'cash_deposit_logged',
    'payment_escalated',
    'acknowledgment_overdue',
    'payment_disputed',
    'dispute_resolved',
    'driver_away',
    'vehicle_submission',
    'driver_application',
    'support_ticket_created',
  ],
  '/driver/notifications': [
    'driver_booked',
    'booking_cancelled',
    'payment_reminder',
    'cash_deposit_reminder',
    'payout_paid',
    'vehicle_submission_approved',
    'vehicle_submission_rejected',
  ],
  '/notifications': [
    'booking_confirmed',
    'booking_unpaid',
    'driver_assigned',
    'driver_arriving',
    'booking_dates_changed',
    'booking_cancelled',
    'payment_recorded',
    'trip_completed',
    'refund_issued',
    'referral_credit_earned',
    'support_ticket_in_progress',
    'support_ticket_resolved',
  ],
}
const manageableEvents = MANAGEABLE_EVENTS_BY_BASE_PATH[props.basePath] || []

function eventLabel(event) {
  return EVENT_LABELS[event] || event
}

function timeAgo(isoString) {
  const seconds = Math.floor((Date.now() - new Date(isoString).getTime()) / 1000)
  if (seconds < 60) return 'just now'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.floor(hours / 24)
  return `${days}d ago`
}

async function toggle() {
  open.value = !open.value
  if (open.value) {
    showPreferences.value = false
    await Promise.all([loadList(), loadPreferences()])
  }
}

async function selectNotification(notification) {
  await markRead(notification)
  open.value = false
  if (notification.link_path) router.push(notification.link_path)
}

function handleOutsideClick(event) {
  if (root.value && !root.value.contains(event.target)) open.value = false
}

onMounted(() => {
  refreshCount()
  pollTimer = setInterval(refreshCount, POLL_INTERVAL_MS)
  document.addEventListener('click', handleOutsideClick)
})

onUnmounted(() => {
  clearInterval(pollTimer)
  document.removeEventListener('click', handleOutsideClick)
})
</script>

<template>
  <div ref="root" class="relative">
    <button
      class="relative flex h-9 w-9 items-center justify-center rounded-full text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
      aria-label="Notifications"
      @click="toggle"
    >
      <svg class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
        <path
          stroke-linecap="round"
          stroke-linejoin="round"
          d="M15 17h5l-1.4-1.4A2 2 0 0 1 18 14.2V11a6 6 0 1 0-12 0v3.2a2 2 0 0 1-.6 1.4L4 17h5m6 0v1a3 3 0 1 1-6 0v-1m6 0H9"
        />
      </svg>
      <span
        v-if="unreadCount > 0"
        class="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-red-500 px-1 text-[10px] font-bold text-white"
      >
        {{ unreadCount > 9 ? '9+' : unreadCount }}
      </span>
    </button>

    <div
      v-if="open"
      class="absolute right-0 z-50 mt-2 w-80 rounded-xl border border-border bg-surface shadow-2xl shadow-black/40"
    >
      <div class="flex items-center justify-between border-b border-border-subtle px-4 py-3">
        <span class="font-display text-sm font-bold text-foreground">
          {{ showPreferences ? 'Notification Settings' : 'Notifications' }}
        </span>
        <div class="flex items-center gap-3">
          <button
            v-if="!showPreferences && unreadCount > 0"
            class="text-xs font-semibold text-accent hover:text-accent-strong"
            @click="markAllRead"
          >
            Mark all read
          </button>
          <button
            class="text-foreground-muted transition hover:text-accent"
            :aria-label="showPreferences ? 'Back to notifications' : 'Notification settings'"
            @click="showPreferences = !showPreferences"
          >
            <svg
              v-if="!showPreferences"
              class="h-4 w-4"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              viewBox="0 0 24 24"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 0 0 2.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 0 0 1.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 0 0-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 0 0-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 0 0-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 0 0-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 0 0 1.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065Z"
              />
              <path stroke-linecap="round" stroke-linejoin="round" d="M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z" />
            </svg>
            <svg v-else class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
        </div>
      </div>

      <div v-if="showPreferences" class="max-h-96 overflow-y-auto p-2">
        <div class="mb-2 border-b border-border-subtle pb-2">
          <label class="flex items-center justify-between gap-3 rounded-lg px-2 py-2 text-sm text-foreground">
            <span>
              Browser Notifications
              <span class="mt-0.5 block text-xs font-normal text-foreground-subtle"
                >Get nudged even when this tab isn't open</span
              >
            </span>
            <button
              v-if="pushStatus === 'subscribed' || pushStatus === 'unsubscribed'"
              type="button"
              role="switch"
              :aria-checked="pushStatus === 'subscribed'"
              :disabled="pushBusy"
              class="relative h-5 w-9 shrink-0 rounded-full transition disabled:opacity-50"
              :class="pushStatus === 'subscribed' ? 'bg-accent-bg' : 'bg-border'"
              @click="togglePush"
            >
              <span
                class="absolute top-0.5 h-4 w-4 rounded-full bg-white transition-transform"
                :class="pushStatus === 'subscribed' ? 'left-4' : 'left-0.5'"
              />
            </button>
            <span v-else-if="pushStatus === 'denied'" class="shrink-0 text-xs text-danger"
              >Blocked in browser settings</span
            >
            <span v-else-if="pushStatus === 'unsupported'" class="shrink-0 text-xs text-foreground-subtle"
              >Not supported here</span
            >
          </label>
        </div>

        <p class="px-2 pb-2 text-xs text-foreground-subtle">Choose which of these you want to hear about.</p>
        <label
          v-for="event in manageableEvents"
          :key="event"
          class="flex items-center justify-between gap-3 rounded-lg px-2 py-2 text-sm text-foreground hover:bg-surface-2"
        >
          <span>{{ eventLabel(event) }}</span>
          <button
            type="button"
            role="switch"
            :aria-checked="!mutedEvents.includes(event)"
            class="relative h-5 w-9 shrink-0 rounded-full transition"
            :class="mutedEvents.includes(event) ? 'bg-border' : 'bg-accent-bg'"
            @click="toggleMute(event)"
          >
            <span
              class="absolute top-0.5 h-4 w-4 rounded-full bg-white transition-transform"
              :class="mutedEvents.includes(event) ? 'left-0.5' : 'left-4'"
            />
          </button>
        </label>
      </div>

      <div v-else class="max-h-96 overflow-y-auto">
        <p v-if="loading" class="p-4 text-center text-xs text-foreground-subtle">Loading...</p>
        <p v-else-if="!items.length" class="p-4 text-center text-xs text-foreground-subtle">No notifications yet.</p>
        <button
          v-for="notification in items"
          :key="notification.id"
          class="flex w-full items-start gap-2.5 border-b border-border-subtle px-4 py-3 text-left transition hover:bg-surface-2"
          @click="selectNotification(notification)"
        >
          <span
            class="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full"
            :class="notification.is_read ? 'bg-transparent' : 'bg-accent-bg-hover'"
          />
          <span class="min-w-0 flex-1">
            <span class="block text-[10px] font-semibold uppercase tracking-wide text-foreground-subtle">
              {{ eventLabel(notification.event) }}
            </span>
            <span class="mt-0.5 block text-sm" :class="notification.is_read ? 'text-foreground-muted' : 'text-foreground'">
              {{ notification.message }}
            </span>
            <span class="mt-0.5 block text-xs text-foreground-subtle">{{ timeAgo(notification.created_at) }}</span>
          </span>
        </button>
      </div>
    </div>
  </div>
</template>
