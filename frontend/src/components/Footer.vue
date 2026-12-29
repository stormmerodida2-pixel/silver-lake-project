<script setup>
import { usePaymentConfig } from '../utils/paymentConfig'
import { buildWhatsAppLink } from '../utils/whatsapp'
import SilverLakeWordmark from './SilverLakeWordmark.vue'

// SilverLake's own Paybill/account/bank, as entered in Admin > M-Pesa (Daraja) - the pay block is
// hidden until an admin has entered them.
const { paybill, paybillSet } = usePaymentConfig()

const year = new Date().getFullYear()
const whatsappHref = buildWhatsAppLink("Hello SilverLake Car Rentals, I'd like to book a car.")

const explore = [
  { to: '/fleet', label: 'Our Fleet' },
  { to: '/book', label: 'Book a Ride' },
  { to: '/drivers', label: 'Our Drivers' },
  { to: '/blog', label: 'Blog' },
  { to: '/contact', label: 'Contact Us' },
]
const help = [
  { to: '/faq', label: 'FAQ' },
  { to: '/refund-policy', label: 'Refunds & Cancellation' },
  { to: '/terms', label: 'Terms of Service' },
  { to: '/privacy', label: 'Privacy Policy' },
]
const towns = ['Nairobi', 'Mombasa', 'Nakuru', 'Eldoret', 'Malindi']
</script>

<template>
  <footer class="border-t border-border-subtle bg-surface">
    <!-- Phones: brand on top, Explore and Help side by side, then pay & reach. Tablets: brand on
         top, the other three in a row. Computers: one row of four columns. -->
    <div
      class="mx-auto grid max-w-6xl grid-cols-2 gap-x-6 gap-y-10 px-4 py-12 sm:px-6 md:grid-cols-3 lg:grid-cols-[1.5fr_1fr_1fr_1.3fr] lg:gap-x-10"
    >
      <div class="col-span-2 md:col-span-3 lg:col-span-1">
        <RouterLink to="/" class="inline-flex items-center gap-2">
          <SilverLakeWordmark size="md" />
        </RouterLink>
        <p class="mt-4 max-w-xs text-sm text-foreground-muted">
          Comfortable, well-kept cars with or without a driver, from Kisumu to anywhere in Kenya.
        </p>

        <div class="mt-5 flex flex-wrap gap-2">
          <a
            href="tel:+254710315345"
            class="inline-flex items-center gap-2 rounded-full border border-accent-border/60 px-4 py-2 text-sm font-semibold text-foreground transition hover:border-accent-border hover:text-accent"
          >
            <svg class="h-4 w-4 text-accent" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path
                stroke-linecap="round"
                stroke-linejoin="round"
                d="M3 5a2 2 0 0 1 2-2h3.28a1 1 0 0 1 .948.684l1.498 4.493a1 1 0 0 1-.502 1.21l-2.257 1.13a11.042 11.042 0 0 0 5.516 5.516l1.13-2.257a1 1 0 0 1 1.21-.502l4.493 1.498A1 1 0 0 1 21 16.72V19a2 2 0 0 1-2 2h-1C9.716 21 3 14.284 3 6V5Z"
              />
            </svg>
            0710 315 345
          </a>
          <a
            :href="whatsappHref"
            target="_blank"
            rel="noopener noreferrer"
            class="inline-flex items-center gap-2 rounded-full bg-emerald-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-emerald-500"
          >
            <svg class="h-4 w-4" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path
                d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 0 1-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 0 1-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 0 1 2.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0 0 12.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 0 0 5.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 0 0-3.48-8.413Z"
              />
            </svg>
            WhatsApp
          </a>
        </div>

        <p class="mt-4 text-sm text-foreground-muted">
          Kisumu, Kenya ·
          <a href="mailto:info@silverlakecarentals.com" class="hover:text-accent">info@silverlakecarentals.com</a>
        </p>
      </div>

      <nav aria-label="Explore">
        <h4 class="text-xs font-semibold uppercase tracking-widest text-accent">Explore</h4>
        <ul class="mt-4 space-y-2.5 text-sm">
          <li v-for="link in explore" :key="link.to">
            <RouterLink :to="link.to" class="text-foreground-secondary transition hover:text-accent">
              {{ link.label }}
            </RouterLink>
          </li>
        </ul>
      </nav>

      <nav aria-label="Help">
        <h4 class="text-xs font-semibold uppercase tracking-widest text-accent">Help</h4>
        <ul class="mt-4 space-y-2.5 text-sm">
          <li v-for="link in help" :key="link.to">
            <RouterLink :to="link.to" class="text-foreground-secondary transition hover:text-accent">
              {{ link.label }}
            </RouterLink>
          </li>
        </ul>
      </nav>

      <div class="col-span-2 md:col-span-1">
        <template v-if="paybillSet">
          <h4 class="text-xs font-semibold uppercase tracking-widest text-accent">Pay with M-Pesa</h4>
          <dl class="mt-4 space-y-1 text-sm">
            <div v-if="paybill.bank" class="text-foreground-muted">{{ paybill.bank }}</div>
            <div class="flex gap-2">
              <dt class="text-foreground-muted">Paybill</dt>
              <dd class="font-semibold text-foreground">{{ paybill.number }}</dd>
            </div>
            <div v-if="paybill.account" class="flex gap-2">
              <dt class="text-foreground-muted">Account</dt>
              <dd class="font-semibold text-foreground">{{ paybill.account }}</dd>
            </div>
          </dl>
        </template>

        <h4 class="text-xs font-semibold uppercase tracking-widest text-accent" :class="paybillSet ? 'mt-7' : ''">
          Across Kenya
        </h4>
        <p class="mt-4 text-sm leading-relaxed text-foreground-secondary">
          {{ towns.join(' · ') }} <span class="text-foreground-muted">and beyond</span>
        </p>
      </div>
    </div>

    <div class="border-t border-border-subtle">
      <div
        class="mx-auto flex max-w-6xl flex-col items-center gap-2 px-4 py-5 text-xs sm:flex-row sm:justify-between sm:px-6"
      >
        <p class="text-foreground-subtle">&copy; {{ year }} SilverLake Car Rentals. All rights reserved.</p>
        <div class="flex flex-col items-center gap-2 sm:flex-row sm:gap-3">
          <p class="text-center font-semibold uppercase tracking-widest text-accent/90">Safe journeys. Happy clients. Every time.</p>
          <a
            :href="whatsappHref"
            target="_blank"
            rel="noopener noreferrer"
            aria-label="Chat on WhatsApp"
            class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-success transition hover:bg-surface-2"
          >
            <svg class="h-5 w-5" fill="currentColor" viewBox="0 0 24 24" aria-hidden="true">
              <path
                d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 0 1-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 0 1-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 0 1 2.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0 0 12.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 0 0 5.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 0 0-3.48-8.413Z"
              />
            </svg>
          </a>
        </div>
      </div>
    </div>
  </footer>
</template>
