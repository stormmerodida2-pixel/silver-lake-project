<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '../stores/auth'
import { confirmDialog } from '../utils/dialogs'
import SilverLakeLogo from '../components/SilverLakeLogo.vue'
import AnnouncementBanner from '../components/AnnouncementBanner.vue'
import NotificationBell from '../components/NotificationBell.vue'
import ThemeToggle from '../components/ThemeToggle.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const baseNavItems = [
  {
    to: '/admin',
    label: 'Dashboard',
    icon: 'M3 13h4v8H3v-8Zm7-7h4v15h-4V6Zm7 4h4v11h-4V10Z',
  },
  {
    to: '/admin/analytics',
    label: 'Analytics',
    icon: 'M9 19v-6a2 2 0 00-2-2H5a2 2 0 00-2 2v6a2 2 0 002 2h2a2 2 0 002-2Zm0 0V9a2 2 0 012-2h2a2 2 0 012 2v10m0 0V5a2 2 0 012-2h2a2 2 0 012 2v14a2 2 0 01-2 2h-2a2 2 0 01-2-2Z',
  },
  {
    to: '/admin/users',
    label: 'Users',
    icon: 'M17 20h5v-2a4 4 0 0 0-3-3.87M9 20H4v-2a4 4 0 0 1 3-3.87m5-2.13a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm7-4a4 4 0 0 1-3 3.87',
  },
  {
    to: '/admin/bookings',
    label: 'Bookings',
    icon: 'M8 3v4M16 3v4M4 9h16M5 6h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z',
  },
  {
    to: '/admin/fleet',
    label: 'Fleet',
    icon: 'M5 17h14M6 17l1.5-5h9L18 17M9 12V8h6v4M10 20a1 1 0 1 0 0-2 1 1 0 0 0 0 2Zm5 0a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z',
  },
  {
    to: '/admin/fleet-types',
    label: 'Fleet Types',
    icon: 'M4 6h16M4 6a2 2 0 012-2h4l2 2h6a2 2 0 012 2v8a2 2 0 01-2 2H6a2 2 0 01-2-2V6Z',
  },
  {
    to: '/admin/fleet-map',
    label: 'Fleet Map',
    icon: 'M9 20l-5.447-2.724A1 1 0 013 16.382V5.618a1 1 0 011.447-.894L9 7m0 13l6-3m-6 3V7m6 10l4.553 2.276A1 1 0 0021 18.382V7.618a1 1 0 00-.553-.894L15 4m0 13V4m0 0L9 7',
  },
  {
    to: '/admin/fleet-partners',
    label: 'Fleet Partners',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M17 20h5v-2a4 4 0 0 0-3-3.87M9 20H4v-2a4 4 0 0 1 3-3.87m5-2.13a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm7-4a4 4 0 0 1-3 3.87M3 7l3-3m0 0 3 3M6 4v9',
  },
  {
    to: '/admin/drivers',
    label: 'Drivers',
    icon: 'M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 14a7 7 0 0 0-7 7h14a7 7 0 0 0-7-7Z',
  },
  {
    to: '/admin/reviews',
    label: 'Reviews',
    icon: 'M11.049 2.927c.3-.921 1.603-.921 1.902 0l1.519 4.674a1 1 0 00.95.69h4.915c.969 0 1.371 1.24.588 1.81l-3.976 2.888a1 1 0 00-.363 1.118l1.518 4.674c.3.922-.755 1.688-1.538 1.118l-3.976-2.888a1 1 0 00-1.176 0l-3.976 2.888c-.783.57-1.838-.197-1.538-1.118l1.518-4.674a1 1 0 00-.363-1.118l-3.976-2.888c-.784-.57-.38-1.81.588-1.81h4.914a1 1 0 00.951-.69l1.519-4.674Z',
  },
  {
    to: '/admin/payouts',
    label: 'Payouts',
    icon: 'M12 8c-1.66 0-3 .9-3 2s1.34 2 3 2 3 .9 3 2-1.34 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V6m0 2v8m0 0v2m0-2c-1.11 0-2.08-.402-2.599-1M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  },
  {
    to: '/admin/refunds',
    label: 'Refunds',
    icon: 'M9 14l-4-4 4-4M5 10h11a4 4 0 0 1 4 4v1',
  },
  {
    to: '/admin/payments',
    label: 'Payments',
    icon: 'M2 10h20M6 15h4M2 6h20a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H2a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z',
  },
  {
    to: '/admin/audit-log',
    label: 'Activity Log',
    icon: 'M12 8v4l3 3m6-3a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z',
  },
  {
    to: '/admin/announcements',
    label: 'Announcements',
    icon: 'M11 5.882V19.24a1.76 1.76 0 01-3.417.592l-2.147-6.15M18 13a3 3 0 100-6M5.436 13.683A4.001 4.001 0 017 6h1.832c4.1 0 7.625-1.234 9.168-3v14c-1.543-1.766-5.067-3-9.168-3H7a3.988 3.988 0 01-1.564-.317z',
  },
  {
    to: '/admin/support',
    label: 'Support Tickets',
    platformOnly: true,
    icon: 'M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z',
  },
  {
    to: '/admin/blog',
    label: 'Blog',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M19 20H5a2 2 0 01-2-2V6a2 2 0 012-2h10l6 6v10a2 2 0 01-2 2ZM9 13h6M9 17h4M13 4v6h6',
  },
  {
    to: '/admin/health',
    label: 'System Health',
    icon: 'M22 12h-4l-3 9L9 3l-3 9H2',
  },
  {
    to: '/admin/platform-fees',
    label: 'Platform Fees',
    icon: 'M9 14.25l6-6m4.5-3.493V21.75l-3.75-1.5-3.75 1.5-3.75-1.5-3.75 1.5V4.757c0-1.108.806-2.057 1.907-2.185a48.507 48.507 0 0111.186 0c1.1.128 1.907 1.077 1.907 2.185z',
  },
  {
    to: '/admin/pay-account',
    label: 'Where You Get Paid',
    orgOnly: true,
    icon: 'M2.25 8.25h19.5M2.25 9h19.5m-16.5 5.25h6m-6 2.25h3m-3.75 3h15a2.25 2.25 0 002.25-2.25V6.75A2.25 2.25 0 0019.5 4.5h-15a2.25 2.25 0 00-2.25 2.25v10.5A2.25 2.25 0 004.5 19.5z',
  },
  {
    to: '/admin/mpesa-settings',
    label: 'M-Pesa (Daraja)',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M10.5 1.5H8.25A2.25 2.25 0 006 3.75v16.5a2.25 2.25 0 002.25 2.25h7.5A2.25 2.25 0 0018 20.25V3.75a2.25 2.25 0 00-2.25-2.25H13.5m-3 0V3h3V1.5m-3 0h3m-3 18.75h3',
  },
  {
    to: '/admin/etims',
    label: 'KRA eTIMS',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M19.5 14.25v-2.625a3.375 3.375 0 00-3.375-3.375h-1.5A1.125 1.125 0 0113.5 7.125v-1.5a3.375 3.375 0 00-3.375-3.375H8.25m0 12.75h7.5m-7.5 3H12M10.5 2.25H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 00-9-9z',
  },
  {
    to: '/admin/referral-settings',
    label: 'Referral Program',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M12 4.5a5.5 5.5 0 019.33 3.976M12 4.5a5.5 5.5 0 00-9.33 3.976M12 4.5v15m0 0l-6-6m6 6l6-6M2.67 8.476C2.24 9.402 2 10.42 2 11.5c0 1.518.474 2.926 1.28 4.083',
  },
  {
    to: '/admin/discounts',
    label: 'Discount Codes',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M9 5H7a2 2 0 00-2 2v2m0 6v2a2 2 0 002 2h2m6-16h2a2 2 0 012 2v2m0 6v2a2 2 0 01-2 2h-2M9 12h6',
  },
  {
    to: '/admin/loyalty-tiers',
    label: 'Loyalty Tiers',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M11.049 2.927c.3-.921 1.603-.921 1.902 0l1.519 4.674a1 1 0 00.95.69h4.915c.969 0 1.371 1.24.588 1.81l-3.976 2.888a1 1 0 00-.363 1.118l1.518 4.674c.3.922-.755 1.688-1.538 1.118l-3.976-2.888a1 1 0 00-1.176 0l-3.976 2.888c-.783.57-1.838-.197-1.538-1.118l1.518-4.674a1 1 0 00-.363-1.118l-3.976-2.888c-.784-.57-.38-1.81.588-1.81h4.914a1 1 0 00.951-.69l1.519-4.674Z',
  },
  {
    to: '/admin/protection-plans',
    label: 'Protection Plans',
    superAdminOnly: true,
    platformOnly: true,
    icon: 'M12 2.25c-3.75 3-8.25 3.75-8.25 3.75v6.75c0 5.25 3.75 8.25 8.25 9.75 4.5-1.5 8.25-4.5 8.25-9.75V6c0 0-4.5-.75-8.25-3.75Z',
  },
]

const navItems = computed(() =>
  baseNavItems.filter((item) => {
    if (item.superAdminOnly && !auth.user?.is_superuser) return false
    // platformOnly hides it from a FleetPartner's own org-admin too, even though they're also
    // is_superuser=True - organization_name is only set for an org-scoped account (see
    // core.models.StaffOrganization / accounts.serializers.UserSerializer.get_organization_name).
    if (item.platformOnly && auth.user?.organization_name) return false
    // orgOnly: a fleet partner's own pages (their pay account) - platform staff edit those per
    // partner from the Fleet Partners list instead.
    if (item.orgOnly && !auth.user?.organization_name) return false
    return true
  }),
)

async function handleLogout() {
  if (!(await confirmDialog('Are you sure you want to log out?'))) return
  auth.logout()
  router.push('/')
}

// Mobile nav: a dropdown panel instead of the old horizontally-scrolling strip, which hid most
// items off-screen with no visual hint more existed. Closes on navigation so it never lingers
// open over the next page - but route.path alone doesn't fire for a link back to the current
// page, and gives no way to dismiss it by tapping elsewhere, so every link also closes it
// directly and a document-level click handler closes it on any click outside both the toggle
// button and the panel itself (same pattern as NotificationBell.vue).
const mobileMenuOpen = ref(false)
const mobileMenuButton = ref(null)
const mobileMenuPanel = ref(null)
watch(
  () => route.path,
  () => {
    mobileMenuOpen.value = false
  },
)

function handleMobileMenuOutsideClick(event) {
  if (
    mobileMenuButton.value &&
    !mobileMenuButton.value.contains(event.target) &&
    mobileMenuPanel.value &&
    !mobileMenuPanel.value.contains(event.target)
  ) {
    mobileMenuOpen.value = false
  }
}

onMounted(() => {
  document.addEventListener('click', handleMobileMenuOutsideClick)
})
onUnmounted(() => {
  document.removeEventListener('click', handleMobileMenuOutsideClick)
})
</script>

<template>
  <div class="flex min-h-screen bg-page">
    <aside class="hidden w-56 shrink-0 flex-col border-r border-border-subtle bg-surface md:flex">
      <RouterLink to="/" class="flex items-center gap-2 border-b border-border-subtle px-5 py-4">
        <SilverLakeLogo :size="26" />
        <span class="text-sm font-extrabold tracking-tight text-foreground">Silver<span class="text-accent">Lake</span> Admin</span>
      </RouterLink>

      <nav class="flex flex-1 flex-col gap-1 p-3">
        <RouterLink
          v-for="item in navItems"
          :key="item.to"
          :to="item.to"
          class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition"
          :class="
            route.path === item.to
              ? 'bg-accent-bg text-on-accent'
              : 'text-foreground-secondary hover:bg-surface-2 hover:text-accent'
          "
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            class="h-5 w-5 shrink-0"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
            stroke-width="1.8"
          >
            <path stroke-linecap="round" stroke-linejoin="round" :d="item.icon" />
          </svg>
          {{ item.label }}
        </RouterLink>
      </nav>

      <div class="border-t border-border-subtle p-3">
        <RouterLink
          to="/account/profile"
          class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            class="h-5 w-5"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
            stroke-width="1.8"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              d="M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 14a7 7 0 0 0-7 7h14a7 7 0 0 0-7-7Z"
            />
          </svg>
          My Profile
        </RouterLink>
        <RouterLink
          to="/"
          class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            class="h-5 w-5"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
            stroke-width="1.8"
          >
            <path stroke-linecap="round" stroke-linejoin="round" d="M10 19l-7-7m0 0l7-7m-7 7h18" />
          </svg>
          Back to Site
        </RouterLink>
        <button
          class="flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
          @click="handleLogout"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            class="h-5 w-5"
            fill="none"
            viewBox="0 0 24 24"
            stroke="currentColor"
            stroke-width="1.8"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              d="M17 16l4-4m0 0l-4-4m4 4H7m6 5v1a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3h4a3 3 0 0 1 3 3v1"
            />
          </svg>
          Log Out
        </button>
      </div>
    </aside>

    <div class="min-w-0 flex-1">
      <header
        class="flex items-center justify-between border-b border-border-subtle bg-page/95 px-4 py-3 backdrop-blur md:px-8"
      >
        <div class="flex items-center gap-2 md:hidden">
          <SilverLakeLogo :size="24" />
          <span class="text-sm font-extrabold tracking-tight text-foreground">Admin</span>
        </div>
        <div class="hidden text-sm text-foreground-muted md:block">{{ route.meta.pageTitle || 'Admin Panel' }}</div>
        <div class="flex items-center gap-2 text-sm text-foreground-secondary sm:gap-3">
          <ThemeToggle />
          <NotificationBell base-path="/admin/notifications" />
          <button
            ref="mobileMenuButton"
            class="flex h-9 w-9 shrink-0 items-center justify-center rounded-md text-foreground-secondary hover:bg-surface-2 hover:text-foreground md:hidden"
            :aria-expanded="mobileMenuOpen"
            aria-label="Toggle menu"
            @click.stop="mobileMenuOpen = !mobileMenuOpen"
          >
            <!-- .stop matters: without it, this click reaches handleMobileMenuOutsideClick with a detached event.target (the icon's path swaps via v-if/v-else the instant mobileMenuOpen flips), which immediately re-closes the menu it just opened. -->
            <svg
              xmlns="http://www.w3.org/2000/svg"
              class="h-5 w-5"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              stroke-width="2"
            >
              <path v-if="!mobileMenuOpen" stroke-linecap="round" stroke-linejoin="round" d="M4 6h16M4 12h16M4 18h16" />
              <path v-else stroke-linecap="round" stroke-linejoin="round" d="M6 18L18 6M6 6l12 12" />
            </svg>
          </button>
          <span
            v-if="auth.user?.organization_name"
            class="hidden rounded-full bg-brand-blue-500/10 px-2 py-0.5 text-xs font-semibold text-brand-blue-400 sm:inline-block"
            :title="`Scoped to ${auth.user.organization_name}'s own data only`"
          >
            {{ auth.user.organization_name }}
          </span>
          <span
            class="hidden rounded-full px-2 py-0.5 text-xs font-semibold sm:inline-block"
            :class="auth.user?.is_superuser ? 'bg-accent-bg/10 text-accent' : 'bg-surface-2 text-foreground-muted'"
          >
            {{
              auth.user?.is_superuser ? (auth.user?.organization_name ? 'Org Admin' : 'Super Admin') : 'Support Staff'
            }}
          </span>
          <RouterLink
            to="/account/profile"
            class="hidden whitespace-nowrap font-display text-sm tracking-wide transition hover:text-accent sm:inline-block sm:text-base"
          >
            Hi, {{ auth.user?.first_name || 'Admin' }}
          </RouterLink>
        </div>
      </header>

      <div v-if="mobileMenuOpen" ref="mobileMenuPanel" class="border-b border-border-subtle bg-surface md:hidden">
        <nav class="flex max-h-[60vh] flex-col gap-1 overflow-y-auto p-3">
          <RouterLink
            v-for="item in navItems"
            :key="item.to"
            :to="item.to"
            class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition"
            :class="
              route.path === item.to
                ? 'bg-accent-bg text-on-accent'
                : 'text-foreground-secondary hover:bg-surface-2 hover:text-accent'
            "
            @click="mobileMenuOpen = false"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              class="h-5 w-5 shrink-0"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              stroke-width="1.8"
            >
              <path stroke-linecap="round" stroke-linejoin="round" :d="item.icon" />
            </svg>
            {{ item.label }}
          </RouterLink>
        </nav>
        <div class="border-t border-border-subtle p-3">
          <RouterLink
            to="/account/profile"
            class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
            @click="mobileMenuOpen = false"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              class="h-5 w-5"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              stroke-width="1.8"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                d="M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 14a7 7 0 0 0-7 7h14a7 7 0 0 0-7-7Z"
              />
            </svg>
            My Profile
          </RouterLink>
          <RouterLink
            to="/"
            class="flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
            @click="mobileMenuOpen = false"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              class="h-5 w-5"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              stroke-width="1.8"
            >
              <path stroke-linecap="round" stroke-linejoin="round" d="M10 19l-7-7m0 0l7-7m-7 7h18" />
            </svg>
            Back to Site
          </RouterLink>
          <button
            class="flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-sm font-medium text-foreground-secondary transition hover:bg-surface-2 hover:text-accent"
            @click="handleLogout"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              class="h-5 w-5"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              stroke-width="1.8"
            >
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                d="M17 16l4-4m0 0l-4-4m4 4H7m6 5v1a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3h4a3 3 0 0 1 3 3v1"
              />
            </svg>
            Log Out
          </button>
        </div>
      </div>

      <main class="px-4 py-8 md:px-8">
        <AnnouncementBanner class="mb-6" />
        <RouterView />
      </main>
    </div>
  </div>
</template>
