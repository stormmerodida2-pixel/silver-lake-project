<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { useAuthStore } from '../stores/auth.js'
import { confirmDialog } from '../utils/dialogs'
import { buildWhatsAppLink } from '../utils/whatsapp'
import NotificationBell from './NotificationBell.vue'
import SilverLakeWordmark from './SilverLakeWordmark.vue'
import ThemeToggle from './ThemeToggle.vue'

const isOpen = ref(false)
const accountOpen = ref(false)
const mobileMenuButton = ref(null)
const mobileMenuPanel = ref(null)
const accountButton = ref(null)
const accountMenu = ref(null)
const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

watch(
  () => route.fullPath,
  () => {
    isOpen.value = false
    accountOpen.value = false
  },
)

function handleOutsideClick(event) {
  if (
    mobileMenuButton.value &&
    !mobileMenuButton.value.contains(event.target) &&
    mobileMenuPanel.value &&
    !mobileMenuPanel.value.contains(event.target)
  ) {
    isOpen.value = false
  }
  if (
    accountOpen.value &&
    !accountButton.value?.contains(event.target) &&
    !accountMenu.value?.contains(event.target)
  ) {
    accountOpen.value = false
  }
}

// Phone side menu: lock the page behind it, move focus into it, and give focus back to the
// menu button when it closes.
const mobileCloseButton = ref(null)
watch(isOpen, async (open) => {
  document.body.style.overflow = open ? 'hidden' : ''
  await nextTick()
  if (open) mobileCloseButton.value?.focus()
  else if (document.activeElement === document.body) mobileMenuButton.value?.focus()
})

function handleKeydown(event) {
  if (event.key !== 'Escape') return
  if (accountOpen.value) {
    accountOpen.value = false
    accountButton.value?.focus()
  }
  isOpen.value = false
}

async function toggleAccountMenu() {
  accountOpen.value = !accountOpen.value
  if (accountOpen.value) {
    await nextTick()
    accountMenu.value?.querySelector('a, button')?.focus()
  }
}

// The bar gets shorter and solid once the page scrolls, so it takes less of a phone screen.
const scrolled = ref(false)
function handleScroll() {
  scrolled.value = window.scrollY > 24
}

// The nav bar is hidden (and unmounted) on the driver portal, so this fires again the moment
// someone navigates back to the main site - catching any role change (e.g. a driver
// application getting approved) that happened since they last logged in.
onMounted(() => {
  auth.refreshProfile()
  document.addEventListener('click', handleOutsideClick)
  document.addEventListener('keydown', handleKeydown)
  window.addEventListener('scroll', handleScroll, { passive: true })
  handleScroll()
})
onUnmounted(() => {
  document.body.style.overflow = ''
  document.removeEventListener('click', handleOutsideClick)
  document.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('scroll', handleScroll)
})

// What visitors come for. Home is the logo; Blog lives in the footer.
const links = [
  { key: 'cars', to: '/fleet', label: 'Cars' },
  { key: 'driver', to: { path: '/fleet', query: { service: 'with_driver' } }, label: 'With a driver' },
  { key: 'partner', to: '/become-a-driver', label: 'List your car' },
  { key: 'contact', to: '/contact', label: 'Contact' },
]
// Cars and With a driver both point at /fleet, so RouterLink's own active class would light up
// both; work it out from the query instead.
function isActive(link) {
  const onFleet = route.path === '/fleet' || route.path.startsWith('/fleet/')
  if (link.key === 'cars') return onFleet && route.query.service !== 'with_driver'
  if (link.key === 'driver') return onFleet && route.query.service === 'with_driver'
  return route.path === link.to
}

const accountLinks = computed(() => {
  const items = [
    { to: '/account/bookings', label: 'My Bookings' },
    { to: '/account/favorites', label: 'Favorites' },
    { to: '/account/profile', label: 'Profile' },
    { to: '/account/support', label: 'Help & Support' },
  ]
  if (auth.user?.driver_status === 'active') items.push({ to: '/driver', label: 'Driver Dashboard', strong: true })
  if (auth.user?.is_staff) items.push({ to: '/admin', label: 'Admin', strong: true })
  return items
})

const whatsappHref = buildWhatsAppLink("Hello SilverLake Car Rentals, I'd like to book a car.")

async function handleLogout() {
  accountOpen.value = false
  if (!(await confirmDialog('Are you sure you want to log out?'))) return
  auth.logout()
  isOpen.value = false
  router.push('/')
}
</script>

<template>
  <header
    class="sticky top-0 z-40 border-b border-border-subtle backdrop-blur transition-[background-color,box-shadow]"
    :class="scrolled ? 'bg-page shadow-lg shadow-black/20' : 'bg-page/95'"
  >
    <nav
      aria-label="Main"
      class="mx-auto flex max-w-7xl items-center gap-6 px-4 transition-[padding] sm:px-6 lg:px-8"
      :class="scrolled ? 'py-2' : 'py-3.5'"
    >
      <RouterLink to="/" class="flex shrink-0 items-center gap-2" aria-label="SilverLake Car Rentals home">
        <SilverLakeWordmark size="nav" />
      </RouterLink>

      <div class="hidden flex-1 items-center justify-center gap-6 md:flex lg:gap-10">
        <RouterLink
          v-for="link in links"
          :key="link.key"
          :to="link.to"
          class="whitespace-nowrap border-b-2 py-2 text-[15px] font-semibold transition hover:text-accent"
          :class="isActive(link) ? 'border-accent-border text-foreground' : 'border-transparent text-foreground-secondary'"
          :aria-current="isActive(link) ? 'page' : undefined"
        >
          {{ link.label }}
        </RouterLink>
      </div>

      <div class="ml-auto flex shrink-0 items-center gap-2 md:ml-0 lg:gap-3">
        <template v-if="auth.isAuthenticated">
          <NotificationBell base-path="/notifications" />
          <div class="relative hidden md:block">
            <button
              ref="accountButton"
              type="button"
              class="flex h-11 items-center gap-2 rounded-full border py-1 pl-1 pr-3 text-[15px] font-medium text-foreground transition hover:border-accent-border"
              :class="accountOpen ? 'border-accent-border bg-surface-2' : 'border-border'"
              aria-haspopup="menu"
              :aria-expanded="accountOpen"
              data-testid="account-menu-button"
              @click.stop="toggleAccountMenu"
            >
              <span class="h-8 w-8 shrink-0 overflow-hidden rounded-full bg-surface-2">
                <img v-if="auth.user?.avatar" :src="auth.user.avatar" alt="" class="h-full w-full object-cover" />
                <span v-else class="flex h-full w-full items-center justify-center text-xs font-bold text-accent">
                  {{ (auth.user?.first_name || '?')[0] }}
                </span>
              </span>
              <span class="whitespace-nowrap">Hi, {{ auth.user?.first_name || 'there' }}</span>
              <svg class="h-4 w-4 transition" :class="accountOpen ? 'rotate-180' : ''" fill="none" stroke="currentColor" stroke-width="2.2" viewBox="0 0 24 24" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" d="M6 9l6 6 6-6" />
              </svg>
            </button>
            <div
              v-if="accountOpen"
              ref="accountMenu"
              role="menu"
              aria-label="Account"
              class="absolute right-0 top-full mt-2 w-64 rounded-2xl border border-border bg-surface p-2 shadow-2xl shadow-black/40"
            >
              <RouterLink
                v-for="item in accountLinks"
                :key="item.to"
                :to="item.to"
                role="menuitem"
                class="flex min-h-11 items-center rounded-lg px-3 text-[15px] hover:bg-surface-2 focus:bg-surface-2 focus:outline-none"
                :class="item.strong ? 'font-semibold text-accent' : 'text-foreground'"
              >
                {{ item.label }}
              </RouterLink>
              <div class="my-1.5 h-px bg-border-subtle"></div>
              <div class="flex min-h-11 items-center justify-between rounded-lg px-3 text-[15px] text-foreground-secondary">
                Theme
                <ThemeToggle />
              </div>
              <div class="my-1.5 h-px bg-border-subtle"></div>
              <button
                type="button"
                role="menuitem"
                class="flex min-h-11 w-full items-center rounded-lg px-3 text-left text-[15px] font-medium text-danger hover:bg-surface-2 focus:bg-surface-2 focus:outline-none"
                @click="handleLogout"
              >
                Log Out
              </button>
            </div>
          </div>
        </template>
        <template v-else>
          <RouterLink
            to="/login"
            class="hidden whitespace-nowrap px-2 py-2.5 text-[15px] font-semibold text-foreground transition hover:text-accent md:block"
          >
            Log In
          </RouterLink>
          <RouterLink
            to="/register"
            class="hidden whitespace-nowrap rounded-lg border border-accent-border px-4 py-2.5 text-sm font-semibold text-accent-strong transition hover:bg-accent-bg hover:text-on-accent md:block"
          >
            Register
          </RouterLink>
        </template>

        <RouterLink
          to="/book"
          class="hidden whitespace-nowrap rounded-lg bg-accent-bg px-5 py-2.5 text-sm font-bold text-on-accent shadow-lg shadow-gold-500/20 transition hover:bg-accent-bg-hover md:block"
        >
          Book Now
        </RouterLink>

        <a
          :href="whatsappHref"
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Chat on WhatsApp"
          class="flex h-11 w-11 items-center justify-center rounded-xl text-success transition hover:bg-surface-2 md:hidden"
        >
          <svg class="h-6 w-6" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
            <path
              d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 0 1-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 0 1-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 0 1 2.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0 0 12.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 0 0 5.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 0 0-3.48-8.413Z"
            />
          </svg>
        </a>

        <button
          ref="mobileMenuButton"
          type="button"
          class="flex h-11 w-11 items-center justify-center rounded-xl border border-border text-foreground transition hover:bg-surface-2 hover:text-accent md:hidden"
          aria-label="Toggle menu"
          :aria-expanded="isOpen"
          @click.stop="isOpen = !isOpen"
        >
          <!-- .stop matters: without it, this click reaches handleOutsideClick with a detached event.target (the icon swaps via v-if/v-else the instant isOpen flips), which immediately re-closes the menu it just opened. -->
          <svg v-if="!isOpen" class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 6h16M4 12h16M4 18h16" />
          </svg>
          <svg v-else class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
          </svg>
        </button>
      </div>
    </nav>

    <!-- Phones: a side menu sliding in from the right, over a dimmed page. Teleported to <body>
         because the header's backdrop-blur would otherwise trap position:fixed inside the bar. -->
    <Teleport to="body">
      <Transition
        enter-active-class="transition-opacity duration-200"
        enter-from-class="opacity-0"
        leave-active-class="transition-opacity duration-150"
        leave-to-class="opacity-0"
      >
        <div v-if="isOpen" class="fixed inset-0 z-50 bg-black/60 md:hidden" aria-hidden="true" @click="isOpen = false"></div>
      </Transition>
      <Transition
        enter-active-class="transition-transform duration-250 ease-out motion-reduce:transition-none"
        enter-from-class="translate-x-full"
        leave-active-class="transition-transform duration-200 ease-in motion-reduce:transition-none"
        leave-to-class="translate-x-full"
      >
        <aside
          v-if="isOpen"
          ref="mobileMenuPanel"
          data-testid="mobile-nav-panel"
          role="dialog"
          aria-modal="true"
          aria-label="Menu"
          class="fixed inset-y-0 right-0 z-50 flex w-[85vw] max-w-sm flex-col border-l border-border-subtle bg-page shadow-2xl shadow-black/50 md:hidden"
        >
          <div class="flex items-center justify-between border-b border-border-subtle px-4 py-3">
            <SilverLakeWordmark size="sm" />
            <button
              ref="mobileCloseButton"
              type="button"
              class="flex h-11 w-11 items-center justify-center rounded-xl border border-border text-foreground transition hover:bg-surface-2 hover:text-accent"
              aria-label="Close menu"
              @click="isOpen = false"
            >
              <svg class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>

          <nav aria-label="Menu" class="flex-1 overflow-y-auto px-3 py-3">
          <RouterLink
            v-for="link in links"
            :key="link.key"
            :to="link.to"
            class="flex min-h-12 items-center rounded-lg px-3 text-[17px] font-semibold hover:bg-surface-2"
            :class="isActive(link) ? 'bg-surface-2 text-accent-strong' : 'text-foreground'"
            :aria-current="isActive(link) ? 'page' : undefined"
            @click="isOpen = false"
          >
            {{ link.label }}
          </RouterLink>

          <div class="my-2 h-px bg-border-subtle"></div>

          <template v-if="auth.isAuthenticated">
            <RouterLink
              v-for="item in accountLinks"
              :key="item.to"
              :to="item.to"
              class="flex min-h-11 items-center rounded-lg px-3 text-[15px] hover:bg-surface-2"
              :class="item.strong ? 'font-semibold text-accent' : 'text-foreground-secondary'"
              @click="isOpen = false"
            >
              {{ item.label }}
            </RouterLink>
          </template>
          <template v-else>
            <RouterLink
              to="/login"
              class="flex min-h-11 items-center rounded-lg px-3 text-[15px] text-foreground-secondary hover:bg-surface-2"
              @click="isOpen = false"
            >
              Log In
            </RouterLink>
            <RouterLink
              to="/register"
              class="flex min-h-11 items-center rounded-lg px-3 text-[15px] text-foreground-secondary hover:bg-surface-2"
              @click="isOpen = false"
            >
              Register
            </RouterLink>
          </template>

          <div class="flex min-h-11 items-center justify-between rounded-lg px-3 text-[15px] text-foreground-secondary">
            Theme
            <ThemeToggle />
          </div>
          <button
            v-if="auth.isAuthenticated"
            type="button"
            class="flex min-h-11 w-full items-center rounded-lg px-3 text-left text-[15px] font-medium text-danger hover:bg-surface-2"
            @click="handleLogout"
          >
            Log Out
          </button>
          </nav>

          <div class="border-t border-border-subtle px-4 pb-[max(1rem,env(safe-area-inset-bottom))] pt-3">
            <RouterLink
              to="/book"
              class="flex h-12 items-center justify-center rounded-xl bg-accent-bg font-bold text-on-accent transition hover:bg-accent-bg-hover"
              @click="isOpen = false"
            >
              Book Now
            </RouterLink>
          </div>
        </aside>
      </Transition>
    </Teleport>
  </header>
</template>
