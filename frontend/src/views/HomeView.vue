<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import apiClient from '../api/client'
import { useAuthStore } from '../stores/auth'
import { useCatalogStore } from '../stores/catalog'
import StickyMobileCTA from '../components/StickyMobileCTA.vue'
import VehicleCard from '../components/VehicleCard.vue'
import ReviewCard from '../components/ReviewCard.vue'
import { getRecentlyViewedIds } from '../utils/recentlyViewed'
import { setStructuredData } from '../utils/seo'
import { buildWhatsAppLink } from '../utils/whatsapp'
import heroTall from '../assets/hero/lake-sunset-tall.webp'
import heroWide from '../assets/hero/lake-sunset-wide.webp'

const auth = useAuthStore()
const catalog = useCatalogStore()
const router = useRouter()

// ── Hero search ──────────────────────────────────────────────────────────────
// Dates and trip type first, like any booking site: the fleet page then checks which cars are
// free on those dates (FleetView reads start_date/end_date/service from the query) and the
// chosen car's Book button carries them on into the booking form.
const todayString = new Date().toISOString().split('T')[0]
const tripModes = [
  { value: 'self_drive', label: 'Self-drive' },
  { value: 'with_driver', label: 'With a driver' },
]
const search = reactive({ service: 'self_drive', start_date: '', end_date: '' })
const searchError = ref('')
watch(
  () => search.start_date,
  (start) => {
    if (start && search.end_date && search.end_date < start) search.end_date = start
  },
)
function searchCars() {
  if (!search.start_date || !search.end_date) {
    searchError.value = 'Pick your pickup and return dates.'
    return
  }
  searchError.value = ''
  router.push({ path: '/fleet', query: { ...search } })
}

// ── Recently viewed ──────────────────────────────────────────────────────────
// Pure localStorage (see utils/recentlyViewed.js) - works for every visitor, signed in or not,
// unlike Favorites/the referral nudge above. IDs are read once on mount (a fresh visit is the
// only time this can meaningfully change) and matched against whatever's already in
// catalog.vehicles, so no extra request - a vehicle since removed from the fleet just quietly
// drops out rather than erroring.
const recentlyViewed = computed(() => {
  const ids = getRecentlyViewedIds()
  return ids.map((id) => catalog.vehicles.find((v) => v.id === id)).filter(Boolean)
})

// ── Favorites ─────────────────────────────────────────────────────────────────
// Signed-in only, and hidden entirely once empty - a "Your Favorites" section with nothing in
// it is worse than no section at all. Not part of useCatalogStore's cache-once pattern (unlike
// vehicles/reviews/drivers) since this is per-user and can change from a single click elsewhere
// on the same page (the heart toggle on any VehicleCard, including these ones).
const favorites = ref([])
async function fetchFavorites() {
  if (!auth.isAuthenticated) return
  try {
    const { data } = await apiClient.get('/vehicles/favorites/')
    favorites.value = data
  } catch {
    // Advisory only - the section just won't show if this fails.
  }
}
function removeFavorite(vehicleId) {
  favorites.value = favorites.value.filter((v) => v.id !== vehicleId)
}

// ── Referral nudge ───────────────────────────────────────────────────────────
// auth.user already carries referral_code/referral_credit_amount straight from login (see
// UserSerializer, reused by /auth/me/) - no extra fetch needed here, same as how NavBar already
// reads auth.user?.driver_status without one. The program itself has worked the whole time; it
// was only ever missing anywhere for a customer to actually notice it (see ProfileView.vue for
// the full version - balance, redemption, etc.).
const referralCode = computed(() => auth.user?.referral_code || '')
const referralCreditAmount = computed(() => auth.user?.referral_credit_amount || 0)
const referralLink = computed(() => `${window.location.origin}/register?ref=${referralCode.value}`)
const referralLinkCopied = ref(false)
async function copyReferralLink() {
  await navigator.clipboard.writeText(referralLink.value)
  referralLinkCopied.value = true
  setTimeout(() => {
    referralLinkCopied.value = false
  }, 2000)
}
const referralWhatsAppHref = computed(
  () =>
    `https://wa.me/?text=${encodeURIComponent(
      `Book with SilverLake Car Rentals and we both get KES ${Number(referralCreditAmount.value).toLocaleString()} in credit: ${referralLink.value}`,
    )}`,
)

const heroSectionRef = ref(null)
const showStickyCta = ref(false)
let heroObserver = null
watch(heroSectionRef, (el) => {
  heroObserver?.disconnect()
  if (!el) return
  heroObserver = new IntersectionObserver(([entry]) => {
    showStickyCta.value = !entry.isIntersecting
  })
  heroObserver.observe(el)
})
onBeforeUnmount(() => heroObserver?.disconnect())

const whatsappHref = buildWhatsAppLink("Hello SilverLake Car Rentals, I'd like to book a car.")

onMounted(() => {
  catalog.fetchVehicles()
  catalog.fetchReviews()
  fetchFavorites()
})

// Real, computed social proof - never a fabricated number. Hidden entirely until there's
// something genuine to show (a brand-new deployment with no trips/reviews yet just gets a
// hero with no stat strip, not a row of zeroes).
const totalTripsCompleted = computed(() =>
  catalog.vehicles.reduce((sum, vehicle) => sum + (vehicle.trips_completed || 0), 0),
)
const FLEET_SIZE_WORTH_SHOWING = 10
const showFleetSize = computed(() => catalog.vehicles.length >= FLEET_SIZE_WORTH_SHOWING)
const averageRating = computed(() => {
  if (!catalog.reviews.length) return null
  const total = catalog.reviews.reduce((sum, review) => sum + review.rating, 0)
  return (total / catalog.reviews.length).toFixed(1)
})
// AggregateRating must nest under the entity it rates, not stand alone - reuses the same @id
// as index.html's own static LocalBusiness block so this describes the same organization
// rather than a second, disconnected one. Guarded on real reviews existing at all (never emit
// a rating for zero reviews) and fires reactively once catalog.reviews finishes loading, not
// just once on mount - matches this file's own watcher idiom below.
watch(
  averageRating,
  (rating) => {
    if (!rating || !catalog.reviews.length) return
    setStructuredData('ld-dynamic-aggregate-rating', {
      '@context': 'https://schema.org',
      '@type': 'AutoRental',
      '@id': 'https://silverlakecarentals.com/#organization',
      name: 'SilverLake Car Rentals',
      url: 'https://silverlakecarentals.com/',
      aggregateRating: {
        '@type': 'AggregateRating',
        ratingValue: rating,
        reviewCount: catalog.reviews.length,
        bestRating: '5',
        worstRating: '1',
      },
    })
  },
  { immediate: true },
)

const heroPoints = ['Pay by M-Pesa prompt to your phone', 'Price shown before you book', 'Self-drive or with a driver']

const trustBadges = [
  { title: 'Safety', text: 'Your safety is our promise', icon: 'shield' },
  { title: 'People', text: 'Professional, friendly chauffeurs', icon: 'people' },
  { title: 'Punctuality', text: 'On time, every time', icon: 'clock' },
  { title: 'Hospitality', text: 'We treat you like family', icon: 'heart' },
  { title: 'Quality', text: 'Well maintained vehicles', icon: 'badge' },
]

const howItWorks = [
  { title: 'Browse & Choose', text: 'Explore the fleet and pick the vehicle that fits your trip.', icon: 'search' },
  {
    title: 'Book Your Dates',
    text: 'Reserve with a 30% deposit via M-Pesa or bank transfer - confirmed once received.',
    icon: 'calendar',
  },
  { title: 'Ride With Confidence', text: 'Meet your chauffeur or grab the keys - we handle the rest.', icon: 'wheel' },
]
</script>

<template>
  <div>
    <!-- Hero: a Lake Victoria sunset photo. It is always dark, so the text uses fixed light colours
         rather than theme tokens and reads the same in light and dark mode. Phones get a portrait
         crop (sky on top for the text, car below); wider screens get the landscape one with the
         car on the right and a navy fade on the left behind the headline. -->
    <section ref="heroSectionRef" class="relative overflow-hidden border-b border-border-subtle bg-navy-950">
      <picture>
        <source media="(min-width: 640px)" :srcset="heroWide" />
        <img
          :src="heroTall"
          alt=""
          fetchpriority="high"
          decoding="async"
          class="absolute inset-0 h-full w-full object-cover object-bottom sm:object-[70%_center]"
        />
      </picture>
      <div
        class="pointer-events-none absolute inset-0 bg-linear-to-b from-navy-950/85 via-navy-950/45 to-transparent sm:bg-linear-to-r sm:from-navy-950/90 sm:via-navy-950/55 sm:to-transparent"
        aria-hidden="true"
      ></div>

      <div
        class="relative mx-auto flex min-h-[40rem] max-w-6xl flex-col px-4 pb-16 pt-12 sm:min-h-[34rem] sm:justify-center sm:px-6 sm:py-24 lg:min-h-[40rem]"
      >
        <div class="max-w-xl">
          <p class="text-sm font-semibold uppercase tracking-widest text-gold-400">Kisumu &bull; Across Kenya</p>
          <h1 class="mt-3 font-display text-4xl font-bold leading-tight text-white drop-shadow-md sm:text-5xl">
            We don't just move you,
            <span class="text-gold-400">we elevate your journey.</span>
          </h1>
          <p class="mt-5 text-slate-200 drop-shadow">
            From the shores of Lake Victoria to every destination in Kenya, we deliver comfort, class and care in every
            mile.
          </p>

        </div>

        <!-- Search first: dates and trip type, then the cars free on those dates. -->
        <form
          class="mt-8 max-w-3xl rounded-2xl border border-white/15 bg-navy-950/80 p-4 shadow-2xl shadow-black/40 backdrop-blur sm:p-5"
          aria-label="Find a car"
          data-testid="hero-search"
          @submit.prevent="searchCars"
        >
          <div role="group" aria-label="Trip type" class="grid grid-cols-2 gap-2 sm:inline-grid">
            <button
              v-for="mode in tripModes"
              :key="mode.value"
              type="button"
              class="min-h-11 rounded-full border px-5 text-sm font-semibold transition"
              :class="
                search.service === mode.value
                  ? 'border-gold-500 bg-gold-500 text-navy-950'
                  : 'border-white/25 text-slate-200 hover:bg-white/10'
              "
              :aria-pressed="search.service === mode.value"
              @click="search.service = mode.value"
            >
              {{ mode.label }}
            </button>
          </div>
          <div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end">
            <label class="block">
              <span class="mb-1 block text-sm font-medium text-slate-200">Pickup date</span>
              <input
                v-model="search.start_date"
                type="date"
                :min="todayString"
                required
                class="h-12 w-full rounded-lg border border-white/20 bg-navy-900 px-3 text-white [color-scheme:dark] focus:border-gold-400 focus:outline-none"
              />
            </label>
            <label class="block">
              <span class="mb-1 block text-sm font-medium text-slate-200">Return date</span>
              <input
                v-model="search.end_date"
                type="date"
                :min="search.start_date || todayString"
                required
                class="h-12 w-full rounded-lg border border-white/20 bg-navy-900 px-3 text-white [color-scheme:dark] focus:border-gold-400 focus:outline-none"
              />
            </label>
            <button
              type="submit"
              class="col-span-2 flex h-12 items-center justify-center gap-2 rounded-lg bg-gold-500 px-6 font-semibold text-navy-950 shadow-lg shadow-gold-500/20 transition hover:bg-gold-400 sm:col-span-1"
            >
              <svg class="h-5 w-5" fill="none" stroke="currentColor" stroke-width="2.2" viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="11" cy="11" r="7" stroke-linecap="round" />
                <path stroke-linecap="round" d="M20 20l-3.5-3.5" />
              </svg>
              Show available cars
            </button>
          </div>
          <p v-if="searchError" class="mt-3 text-sm text-red-300" role="alert">{{ searchError }}</p>
        </form>
        <ul class="mt-5 flex flex-wrap gap-x-6 gap-y-2 text-sm font-medium text-white drop-shadow-[0_1px_2px_rgba(0,0,0,0.9)]">
          <li v-for="point in heroPoints" :key="point" class="flex items-center gap-2">
            <svg class="h-4 w-4 text-gold-400" fill="none" stroke="currentColor" stroke-width="2.4" viewBox="0 0 24 24" aria-hidden="true">
              <path stroke-linecap="round" stroke-linejoin="round" d="M5 12l4 4 10-10" />
            </svg>
            {{ point }}
          </li>
        </ul>
        <div class="max-w-xl">

          <p v-if="averageRating" class="mt-4 flex items-center gap-1.5 text-sm text-slate-200 sm:hidden">
            <span class="font-semibold text-white">{{ averageRating }}<span class="text-gold-400">&#9733;</span></span>
            <span>from {{ catalog.reviews.length }} review{{ catalog.reviews.length === 1 ? '' : 's' }}</span>
          </p>

          <!-- Leads with the rating: a small fleet count ("5 vehicles") undersells the business, so
               it only appears once the fleet reaches FLEET_SIZE_WORTH_SHOWING. -->
          <dl
            v-if="averageRating || showFleetSize || totalTripsCompleted > 0"
            class="mt-10 hidden flex-wrap gap-x-10 gap-y-4 border-t border-white/20 pt-6 sm:flex"
          >
            <div v-if="averageRating">
              <dt class="font-display text-2xl font-bold text-white">
                {{ averageRating }}<span class="text-gold-400">&#9733;</span>
              </dt>
              <dd class="text-xs uppercase tracking-wide text-slate-300">
                From {{ catalog.reviews.length }} review{{ catalog.reviews.length === 1 ? '' : 's' }}
              </dd>
            </div>
            <div v-if="showFleetSize">
              <dt class="font-display text-2xl font-bold text-white">{{ catalog.vehicles.length }}</dt>
              <dd class="text-xs uppercase tracking-wide text-slate-300">Vehicles in the fleet</dd>
            </div>
            <div v-if="totalTripsCompleted > 0">
              <dt class="font-display text-2xl font-bold text-white">{{ totalTripsCompleted }}+</dt>
              <dd class="text-xs uppercase tracking-wide text-slate-300">Trips completed</dd>
            </div>
          </dl>
        </div>
      </div>

      <svg
        class="absolute inset-x-0 -bottom-1 h-10 w-full text-surface"
        viewBox="0 0 1440 60"
        preserveAspectRatio="none"
        fill="currentColor"
        aria-hidden="true"
      >
        <path d="M0,32 C240,60 480,0 720,20 C960,40 1200,10 1440,30 L1440,60 L0,60 Z" />
      </svg>
    </section>

    <!-- Fleet preview -->
    <section class="border-t border-border-subtle bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <p v-reveal class="text-center text-sm font-semibold uppercase tracking-widest text-accent">
          Handpicked &amp; well maintained
        </p>
        <h2 v-reveal class="mt-2 text-center font-display text-3xl font-bold text-foreground">
          Our Fleet. <span class="text-accent">Comfort for every need.</span>
        </h2>

        <div class="mt-8 grid gap-6 sm:mt-10 sm:grid-cols-2 lg:grid-cols-4">
          <VehicleCard v-for="vehicle in catalog.vehicles.slice(0, 4)" :key="vehicle.id" v-reveal :vehicle="vehicle" />
        </div>

        <div class="mt-8 text-center">
          <RouterLink to="/fleet" class="font-semibold text-accent hover:text-accent-strong">
            View full fleet &rarr;
          </RouterLink>
        </div>
      </div>
    </section>

    <!-- Favorites - signed-in customers only, and only once they've actually saved something. -->
    <section v-if="favorites.length" v-reveal class="border-b border-border-subtle bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <div class="flex flex-wrap items-end justify-between gap-4">
          <div>
            <p class="text-sm font-semibold uppercase tracking-widest text-accent">Welcome back</p>
            <h2 class="mt-2 font-display text-3xl font-bold text-foreground">Your Favorites</h2>
          </div>
          <RouterLink to="/account/favorites" class="font-semibold text-accent hover:text-accent-strong">
            Manage favorites &rarr;
          </RouterLink>
        </div>

        <div class="mt-8 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
          <VehicleCard
            v-for="vehicle in favorites.slice(0, 4)"
            :key="vehicle.id"
            v-reveal
            :vehicle="vehicle"
            @unfavorited="removeFavorite"
          />
        </div>
      </div>
    </section>

    <!-- Recently viewed - every visitor, signed in or not (pure localStorage, see
         utils/recentlyViewed.js), unlike Favorites/the referral nudge below it. -->
    <section v-if="recentlyViewed.length" v-reveal class="border-b border-border-subtle bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <p class="text-sm font-semibold uppercase tracking-widest text-accent">Pick up where you left off</p>
        <h2 class="mt-2 font-display text-3xl font-bold text-foreground">Recently Viewed</h2>

        <div class="mt-8 grid gap-6 sm:grid-cols-2 lg:grid-cols-4">
          <VehicleCard v-for="vehicle in recentlyViewed.slice(0, 4)" :key="vehicle.id" v-reveal :vehicle="vehicle" />
        </div>
      </div>
    </section>

    <!-- Referral nudge - signed-in only, same gate as Favorites above it. A compact banner
         rather than a full section: unlike Favorites/Recently Viewed there's nothing to browse
         here, just one thing to notice and act on. -->
    <section v-if="referralCode" v-reveal class="border-b border-border-subtle bg-surface">
      <div
        class="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 py-6 sm:px-6"
      >
        <div>
          <p class="font-display text-lg font-bold text-foreground">
            Give KES {{ Number(referralCreditAmount).toLocaleString() }}, Get KES
            {{ Number(referralCreditAmount).toLocaleString() }}
          </p>
          <p class="mt-1 text-sm text-foreground-secondary">
            Share your code - once a friend's first trip is confirmed, you both earn credit.
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-3">
          <span class="rounded-md bg-surface-2 px-3 py-1.5 font-mono text-sm font-bold tracking-widest text-accent">
            {{ referralCode }}
          </span>
          <button
            type="button"
            class="rounded-md border border-accent-border-strong px-3 py-1.5 text-sm font-semibold text-accent transition hover:bg-accent-bg hover:text-on-accent"
            @click="copyReferralLink"
          >
            {{ referralLinkCopied ? 'Copied!' : 'Copy Link' }}
          </button>
          <a
            :href="referralWhatsAppHref"
            target="_blank"
            rel="noopener noreferrer"
            class="rounded-md bg-accent-bg px-3 py-1.5 text-sm font-semibold text-on-accent transition hover:bg-accent-bg-hover"
          >
            Share via WhatsApp
          </a>
        </div>
      </div>
    </section>

    <!-- Rooted in Kisumu banner -->
    <section v-reveal class="border-b border-border-subtle bg-surface">
      <div class="mx-auto grid max-w-6xl gap-8 px-4 py-10 sm:px-6 md:grid-cols-2">
        <div>
          <h2 class="font-display text-2xl font-bold text-foreground">
            Rooted in Kisumu. <span class="text-accent">Driven across Kenya.</span>
          </h2>
          <p class="mt-2 text-sm text-foreground-secondary">
            We are more than a car hire company. We are your travel partners. Anywhere. Anytime.
          </p>
        </div>
        <ul class="flex flex-col justify-center gap-4 text-sm text-foreground">
          <li class="flex items-center gap-3">
            <span
              class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-accent-border/40 bg-page text-accent"
            >
              <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
                <path
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  d="M12 21s6-5.2 6-10.5A6 6 0 0 0 6 10.5C6 15.8 12 21 12 21Z"
                />
                <circle cx="12" cy="10.5" r="2.2" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </span>
            Local Expertise
          </li>
          <li class="flex items-center gap-3">
            <span
              class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-accent-border/40 bg-page text-accent"
            >
              <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
                <path stroke-linecap="round" stroke-linejoin="round" d="M3 17l4-7 3 4 3-6 5 9" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M3 20h18" />
              </svg>
            </span>
            National Reach
          </li>
          <li class="flex items-center gap-3">
            <span
              class="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-accent-border/40 bg-page text-accent"
            >
              <svg class="h-4 w-4" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
                <path
                  d="M12 21s-6.716-4.35-9.428-8.028C.86 10.42 1.02 7.36 3.343 5.6a5.5 5.5 0 0 1 7.657 1.02L12 7.8l1-1.18a5.5 5.5 0 0 1 7.657-1.02c2.323 1.76 2.483 4.82.77 7.372C18.716 16.65 12 21 12 21Z"
                />
              </svg>
            </span>
            Personal Touch
          </li>
        </ul>
      </div>
    </section>

    <!-- How it works -->
    <section v-reveal class="bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <p class="text-center text-sm font-semibold uppercase tracking-widest text-accent">
          Simple, from booking to ride
        </p>
        <h2 class="mt-2 text-center font-display text-3xl font-bold text-foreground">How It Works</h2>

        <div class="relative mt-10 grid gap-8 sm:mt-14 sm:grid-cols-3 sm:gap-10">
          <div class="absolute left-[16.5%] right-[16.5%] top-8 hidden h-px bg-surface-2 sm:block"></div>

          <div
            v-for="(step, index) in howItWorks"
            :key="step.title"
            class="relative flex flex-col items-center text-center"
          >
            <div
              class="relative z-10 flex h-14 w-14 items-center justify-center rounded-full border-2 border-accent-border bg-surface text-accent sm:h-16 sm:w-16"
            >
              <svg
                v-if="step.icon === 'search'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <circle cx="10.5" cy="10.5" r="6.5" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M20 20l-4.35-4.35" />
              </svg>
              <svg
                v-else-if="step.icon === 'calendar'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <rect x="4" y="5" width="16" height="15" rx="2" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M4 10h16M8 3v4M16 3v4" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M9 14.5l2 2 4-4.5" />
              </svg>
              <svg v-else class="h-6 w-6" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
                <circle cx="12" cy="12" r="8.5" stroke-linecap="round" stroke-linejoin="round" />
                <circle cx="12" cy="12" r="2" stroke-linecap="round" stroke-linejoin="round" />
                <path
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  d="M12 5.5v4M6.3 15.3l3.2-2.2M17.7 15.3l-3.2-2.2"
                />
              </svg>
            </div>
            <p class="mt-5 font-display text-lg font-bold text-foreground">
              <span class="text-accent-strong">{{ String(index + 1).padStart(2, '0') }}.</span> {{ step.title }}
            </p>
            <p class="mt-1 max-w-64 text-sm text-foreground-muted">{{ step.text }}</p>
          </div>
        </div>
      </div>
    </section>

    <!-- Experience / trust badges -->
    <section class="relative overflow-hidden border-y border-border-subtle bg-surface">
      <!-- Stands in for the flyer's fisherman-at-sunset photo - a warm horizon-glow gradient,
           not a fabricated photo of a real person or place. -->
      <div
        class="pointer-events-none absolute inset-x-0 bottom-0 h-64 bg-linear-to-t from-gold-500/10 via-brand-blue-500/5 to-transparent"
      ></div>
      <div class="pointer-events-none absolute -left-20 top-1/3 h-72 w-72 rounded-full bg-accent-bg/10 blur-3xl"></div>

      <div class="relative mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-14">
        <h2 v-reveal class="text-center font-display text-2xl font-bold text-foreground">
          It's not just a journey, <span class="text-accent">it's an experience.</span>
        </h2>
        <div class="mt-8 grid gap-4 sm:mt-10 sm:grid-cols-2 lg:grid-cols-5">
          <div
            v-for="badge in trustBadges"
            :key="badge.title"
            v-reveal
            class="flex items-start gap-3 rounded-xl border border-border-subtle bg-page/50 p-4 text-left transition hover:border-accent-border/50"
          >
            <span
              class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border border-accent-border/40 bg-page text-accent"
            >
              <svg
                v-if="badge.icon === 'shield'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <path
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  d="M12 3.5l6.5 2.5v4.8c0 4.6-2.9 8-6.5 9.7-3.6-1.7-6.5-5.1-6.5-9.7V6l6.5-2.5z"
                />
                <path stroke-linecap="round" stroke-linejoin="round" d="M9 12.3l2 2 4.5-4.5" />
              </svg>
              <svg
                v-else-if="badge.icon === 'people'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <circle cx="9" cy="8" r="3" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M3.5 19c0-3 2.5-5 5.5-5s5.5 2 5.5 5" />
                <circle cx="17" cy="9" r="2.4" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M15 14.2c2.2.3 4 2 4.5 4.3" />
              </svg>
              <svg
                v-else-if="badge.icon === 'clock'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <circle cx="12" cy="12" r="8.5" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M12 7.5V12l3 2" />
              </svg>
              <svg
                v-else-if="badge.icon === 'heart'"
                class="h-6 w-6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.8"
                viewBox="0 0 24 24"
              >
                <path
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  d="M12 21s-6.716-4.35-9.428-8.028C.86 10.42 1.02 7.36 3.343 5.6a5.5 5.5 0 0 1 7.657 1.02L12 7.8l1-1.18a5.5 5.5 0 0 1 7.657-1.02c2.323 1.76 2.483 4.82.77 7.372C18.716 16.65 12 21 12 21Z"
                />
              </svg>
              <svg v-else class="h-6 w-6" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
                <circle cx="12" cy="9" r="5.5" stroke-linecap="round" stroke-linejoin="round" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M9 9l2 2 4-4" />
                <path stroke-linecap="round" stroke-linejoin="round" d="M9 13.8L7.5 21l4.5-2.5 4.5 2.5-1.5-7.2" />
              </svg>
            </span>
            <div>
              <p class="font-semibold text-accent">{{ badge.title }}</p>
              <p class="mt-0.5 text-sm text-foreground-secondary">{{ badge.text }}</p>
            </div>
          </div>
        </div>

        <div
          v-reveal
          class="mx-auto mt-14 flex max-w-lg flex-col items-center gap-2 rounded-2xl border border-accent-border/30 bg-page/60 px-8 py-6 text-center"
        >
          <svg class="h-7 w-7 text-accent" fill="currentColor" viewBox="0 0 24 24">
            <path d="M4 18h16v2H4v-2ZM4 8l3.5 2.5L12 5l4.5 5.5L20 8v8H4V8Z" />
          </svg>
          <p class="font-display text-lg font-bold text-foreground">
            Your Comfort. <span class="text-accent">Our Commitment.</span>
          </p>
          <p class="font-display text-base italic text-foreground-secondary">Karibu sana!</p>
        </div>
      </div>
    </section>

    <!-- Become a driver CTA (hidden once you're already an active driver-partner) -->
    <section v-if="auth.user?.driver_status !== 'active'" class="bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <div
          v-reveal
          class="flex flex-col items-center justify-between gap-6 rounded-2xl border border-border-subtle bg-surface px-6 py-10 text-center sm:px-12 md:flex-row md:text-left"
        >
          <div>
            <h2 class="font-display text-2xl font-bold text-foreground">
              Own a car? <span class="text-accent">Partner with SilverLake.</span>
            </h2>
            <p class="mt-2 max-w-xl text-sm text-foreground-secondary">
              List your vehicle with us and start earning as a driver-partner. Applications are reviewed by our team
              before you go live.
            </p>
          </div>
          <p
            v-if="auth.user?.driver_status === 'suspended'"
            class="shrink-0 rounded-md border border-danger-border px-6 py-3 font-semibold text-danger"
          >
            Currently Suspended
          </p>
          <RouterLink
            v-else
            to="/become-a-driver"
            class="shrink-0 rounded-md bg-accent-bg px-6 py-3 font-semibold text-on-accent transition hover:bg-accent-bg-hover"
          >
            Become a Driver
          </RouterLink>
        </div>
      </div>
    </section>

    <!-- Reviews preview -->
    <section class="border-t border-border-subtle bg-page">
      <div class="mx-auto max-w-6xl px-4 py-12 sm:px-6 sm:py-16">
        <p
          v-if="averageRating"
          v-reveal
          class="text-center text-sm font-semibold uppercase tracking-widest text-accent"
        >
          {{ averageRating }}&#9733; average &middot; real reviews from real trips
        </p>
        <h2 v-reveal class="mt-2 text-center font-display text-3xl font-bold text-foreground">What our clients say</h2>
        <div class="mt-10 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          <ReviewCard v-for="review in catalog.reviews.slice(0, 3)" :key="review.id" v-reveal :review="review" />
        </div>
        <div class="mt-8 text-center">
          <RouterLink to="/reviews" class="font-semibold text-accent hover:text-accent-strong">
            Read all reviews &rarr;
          </RouterLink>
        </div>
      </div>
    </section>

    <StickyMobileCTA :visible="showStickyCta" book-href="/book" :whatsapp-href="whatsappHref" />
  </div>
</template>
