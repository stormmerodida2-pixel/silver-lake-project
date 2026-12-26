import { createRouter, createWebHistory } from 'vue-router'

import { useAuthStore } from '../stores/auth'
import { trackEvent, trackPageView } from '../utils/analytics'
import { clearAllDynamicStructuredData, setPageMeta } from '../utils/seo'

const routes = [
  {
    path: '/',
    name: 'home',
    component: () => import('../views/HomeView.vue'),
    meta: { title: 'SilverLake Car Rentals | Car Hire in Kisumu & Across Kenya' },
  },
  {
    path: '/fleet',
    name: 'fleet',
    component: () => import('../views/FleetView.vue'),
    meta: { title: 'Our Fleet | SilverLake Car Rentals' },
  },
  {
    path: '/fleet/:id',
    name: 'vehicle-detail',
    component: () => import('../views/VehicleDetailView.vue'),
    meta: { title: 'Vehicle Details | SilverLake Car Rentals' },
  },
  {
    path: '/drivers',
    name: 'drivers',
    component: () => import('../views/DriversView.vue'),
    meta: { title: 'Our Drivers | SilverLake Car Rentals' },
  },
  {
    path: '/reviews',
    name: 'reviews',
    component: () => import('../views/ReviewsView.vue'),
    meta: { title: 'Customer Reviews | SilverLake Car Rentals' },
  },
  {
    path: '/blog',
    name: 'blog',
    component: () => import('../views/BlogView.vue'),
    meta: {
      title: 'Travel Tips & Guides | SilverLake Car Rentals',
      description: 'Kisumu and Kenya travel tips, destination guides, and news from the SilverLake fleet.',
    },
  },
  {
    path: '/blog/:slug',
    name: 'blog-post',
    component: () => import('../views/BlogPostView.vue'),
    meta: { title: 'SilverLake Car Rentals Blog' },
  },
  {
    path: '/contact',
    name: 'contact',
    component: () => import('../views/ContactView.vue'),
    meta: { title: 'Contact Us | SilverLake Car Rentals' },
  },
  {
    path: '/terms',
    name: 'terms',
    component: () => import('../views/legal/TermsView.vue'),
    meta: { title: 'Terms of Service | SilverLake Car Rentals' },
  },
  {
    path: '/privacy',
    name: 'privacy',
    component: () => import('../views/legal/PrivacyView.vue'),
    meta: { title: 'Privacy Policy | SilverLake Car Rentals' },
  },
  {
    path: '/refund-policy',
    name: 'refund-policy',
    component: () => import('../views/legal/RefundPolicyView.vue'),
    meta: { title: 'Refund & Cancellation Policy | SilverLake Car Rentals' },
  },
  {
    path: '/faq',
    name: 'faq',
    component: () => import('../views/FAQView.vue'),
    meta: {
      title: 'FAQ - Car Hire in Kisumu | SilverLake Car Rentals',
      description:
        'Answers to common questions about deposits, cancellations, refunds, required documents and payment methods for renting a car in Kisumu with SilverLake.',
    },
  },
  {
    path: '/book',
    name: 'book',
    component: () => import('../views/BookingView.vue'),
    meta: { title: 'Book Your Ride | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('../views/LoginView.vue'),
    meta: { title: 'Log In | SilverLake Car Rentals' },
  },
  {
    path: '/register',
    name: 'register',
    component: () => import('../views/RegisterView.vue'),
    meta: { title: 'Sign Up | SilverLake Car Rentals' },
  },
  {
    path: '/activate/:uid/:token',
    name: 'activate',
    component: () => import('../views/ActivateAccountView.vue'),
    meta: { title: 'Activate Account | SilverLake Car Rentals' },
  },
  {
    path: '/forgot-password',
    name: 'forgot-password',
    component: () => import('../views/ForgotPasswordView.vue'),
    meta: { title: 'Forgot Password | SilverLake Car Rentals' },
  },
  {
    path: '/reset-password/:uid/:token',
    name: 'reset-password',
    component: () => import('../views/ResetPasswordView.vue'),
    meta: { title: 'Reset Password | SilverLake Car Rentals' },
  },
  {
    path: '/account/profile',
    name: 'profile',
    component: () => import('../views/ProfileView.vue'),
    meta: { title: 'My Profile | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/account/change-password',
    name: 'change-password',
    component: () => import('../views/ChangePasswordView.vue'),
    meta: { title: 'Change Password | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/account/bookings',
    name: 'my-bookings',
    component: () => import('../views/MyBookingsView.vue'),
    meta: { title: 'My Bookings | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/account/favorites',
    name: 'favorites',
    component: () => import('../views/FavoritesView.vue'),
    meta: { title: 'My Favorites | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/account/support',
    name: 'my-support',
    component: () => import('../views/MySupportView.vue'),
    meta: { title: 'Support | SilverLake Car Rentals', requiresAuth: true },
  },
  {
    path: '/become-a-driver',
    name: 'become-a-driver',
    component: () => import('../views/BecomeDriverView.vue'),
    meta: { title: 'Become a Driver | SilverLake Car Rentals' },
  },
  {
    path: '/pay/:token',
    name: 'pay-booking',
    component: () => import('../views/PayBookingView.vue'),
    meta: { title: 'Pay for Your Trip | SilverLake Car Rentals' },
  },
  {
    path: '/invoice/:token',
    name: 'invoice',
    component: () => import('../views/InvoiceView.vue'),
    meta: { title: 'Invoice | SilverLake Car Rentals' },
  },
  {
    path: '/dispute-payment/:token/:paymentId',
    name: 'dispute-payment',
    component: () => import('../views/DisputePaymentView.vue'),
    meta: { title: 'Dispute a Payment | SilverLake Car Rentals' },
  },
  {
    path: '/driver',
    component: () => import('../layouts/DriverLayout.vue'),
    meta: { requiresDriver: true, hideChrome: true },
    children: [
      {
        path: '',
        name: 'driver-dashboard',
        component: () => import('../views/driver/DriverDashboardView.vue'),
        meta: { title: 'Driver Dashboard | SilverLake Car Rentals', pageTitle: 'Dashboard' },
      },
      {
        path: 'vehicles',
        name: 'driver-vehicles',
        component: () => import('../views/driver/DriverVehiclesView.vue'),
        meta: { title: 'My Vehicles | SilverLake Car Rentals', pageTitle: 'My Vehicles' },
      },
      {
        path: 'bookings',
        name: 'driver-bookings',
        component: () => import('../views/driver/DriverBookingsView.vue'),
        meta: { title: 'My Bookings | SilverLake Car Rentals', pageTitle: 'My Bookings' },
      },
      {
        path: 'platform-fees',
        name: 'driver-platform-fees',
        component: () => import('../views/driver/DriverPlatformFeesView.vue'),
        meta: { title: 'Platform Fees | SilverLake Car Rentals', pageTitle: 'Platform Fees' },
      },
      {
        path: 'pay-account',
        name: 'driver-pay-account',
        component: () => import('../views/driver/DriverPayAccountView.vue'),
        meta: { title: 'Where You Get Paid | SilverLake Car Rentals', pageTitle: 'Where You Get Paid' },
      },
    ],
  },
  {
    path: '/admin',
    component: () => import('../layouts/AdminLayout.vue'),
    meta: { requiresStaff: true, hideChrome: true },
    children: [
      {
        path: '',
        name: 'admin-dashboard',
        component: () => import('../views/admin/AdminDashboardView.vue'),
        meta: { title: 'Admin Dashboard | SilverLake Car Rentals', pageTitle: 'Dashboard' },
      },
      {
        path: 'users',
        name: 'admin-users',
        component: () => import('../views/admin/AdminUsersView.vue'),
        meta: { title: 'Manage Users | SilverLake Car Rentals', pageTitle: 'Users' },
      },
      {
        path: 'bookings',
        name: 'admin-bookings',
        component: () => import('../views/admin/AdminBookingsView.vue'),
        meta: { title: 'Manage Bookings | SilverLake Car Rentals', pageTitle: 'Bookings' },
      },
      {
        path: 'fleet',
        name: 'admin-fleet',
        component: () => import('../views/admin/AdminFleetView.vue'),
        meta: { title: 'Manage Fleet | SilverLake Car Rentals', pageTitle: 'Fleet' },
      },
      {
        path: 'fleet-types',
        name: 'admin-fleet-types',
        component: () => import('../views/admin/AdminFleetTypesView.vue'),
        meta: { title: 'Manage Fleet Types | SilverLake Car Rentals', pageTitle: 'Fleet Types' },
      },
      {
        path: 'fleet-partners',
        name: 'admin-fleet-partners',
        component: () => import('../views/admin/AdminFleetPartnersView.vue'),
        meta: { title: 'Fleet Partners | SilverLake Car Rentals', pageTitle: 'Fleet Partners' },
      },
      {
        path: 'fleet-map',
        name: 'admin-fleet-map',
        component: () => import('../views/admin/AdminFleetMapView.vue'),
        meta: { title: 'Fleet Map | SilverLake Car Rentals', pageTitle: 'Fleet Map' },
      },
      {
        path: 'drivers',
        name: 'admin-drivers',
        component: () => import('../views/admin/AdminDriversView.vue'),
        meta: { title: 'Manage Drivers | SilverLake Car Rentals', pageTitle: 'Drivers' },
      },
      {
        path: 'reviews',
        name: 'admin-reviews',
        component: () => import('../views/admin/AdminReviewsView.vue'),
        meta: { title: 'Review Moderation | SilverLake Car Rentals', pageTitle: 'Reviews' },
      },
      {
        path: 'payouts',
        name: 'admin-payouts',
        component: () => import('../views/admin/AdminPayoutsView.vue'),
        meta: { title: 'Payouts | SilverLake Car Rentals', pageTitle: 'Payouts' },
      },
      {
        path: 'refunds',
        name: 'admin-refunds',
        component: () => import('../views/admin/AdminRefundsView.vue'),
        meta: { title: 'Refunds | SilverLake Car Rentals', pageTitle: 'Refunds' },
      },
      {
        path: 'payments',
        name: 'admin-payments',
        component: () => import('../views/admin/AdminPaymentsView.vue'),
        meta: { title: 'Payments | SilverLake Car Rentals', pageTitle: 'Payments' },
      },
      {
        path: 'audit-log',
        name: 'admin-audit-log',
        component: () => import('../views/admin/AdminAuditLogView.vue'),
        meta: { title: 'Activity Log | SilverLake Car Rentals', pageTitle: 'Activity Log' },
      },
      {
        path: 'announcements',
        name: 'admin-announcements',
        component: () => import('../views/admin/AdminAnnouncementsView.vue'),
        meta: { title: 'Announcements | SilverLake Car Rentals', pageTitle: 'Announcements' },
      },
      {
        path: 'blog',
        name: 'admin-blog',
        component: () => import('../views/admin/AdminBlogView.vue'),
        meta: { title: 'Manage Blog | SilverLake Car Rentals', pageTitle: 'Blog' },
      },
      {
        path: 'health',
        name: 'admin-health',
        component: () => import('../views/admin/AdminHealthView.vue'),
        meta: { title: 'System Health | SilverLake Car Rentals', pageTitle: 'System Health' },
      },
      {
        path: 'platform-fees',
        name: 'admin-platform-fees',
        component: () => import('../views/admin/AdminPlatformFeesView.vue'),
        meta: { title: 'Platform Fees | SilverLake Car Rentals', pageTitle: 'Platform Fees' },
      },
      {
        path: 'pay-account',
        name: 'admin-pay-account',
        component: () => import('../views/admin/AdminPayAccountView.vue'),
        meta: { title: 'Where You Get Paid | SilverLake Car Rentals', pageTitle: 'Where You Get Paid' },
      },
      {
        path: 'mpesa-settings',
        name: 'admin-mpesa-settings',
        component: () => import('../views/admin/AdminMpesaSettingsView.vue'),
        meta: { title: 'M-Pesa (Daraja) | SilverLake Car Rentals', pageTitle: 'M-Pesa (Daraja)' },
      },
      {
        path: 'etims',
        name: 'admin-etims',
        component: () => import('../views/admin/AdminEtimsSettingsView.vue'),
        meta: { title: 'KRA eTIMS | SilverLake Car Rentals', pageTitle: 'KRA eTIMS' },
      },
      {
        path: 'referral-settings',
        name: 'admin-referral-settings',
        component: () => import('../views/admin/AdminReferralSettingsView.vue'),
        meta: { title: 'Referral Program | SilverLake Car Rentals', pageTitle: 'Referral Program' },
      },
      {
        path: 'discounts',
        name: 'admin-discounts',
        component: () => import('../views/admin/AdminDiscountsView.vue'),
        meta: { title: 'Discount Codes | SilverLake Car Rentals', pageTitle: 'Discount Codes' },
      },
      {
        path: 'loyalty-tiers',
        name: 'admin-loyalty-tiers',
        component: () => import('../views/admin/AdminLoyaltyTiersView.vue'),
        meta: { title: 'Loyalty Tiers | SilverLake Car Rentals', pageTitle: 'Loyalty Tiers' },
      },
      {
        path: 'protection-plans',
        name: 'admin-protection-plans',
        component: () => import('../views/admin/AdminProtectionPlansView.vue'),
        meta: { title: 'Protection Plans | SilverLake Car Rentals', pageTitle: 'Protection Plans' },
      },
      {
        path: 'corporate-accounts',
        name: 'admin-corporate-accounts',
        component: () => import('../views/admin/AdminCorporateAccountsView.vue'),
        meta: { title: 'Corporate Accounts | SilverLake Car Rentals', pageTitle: 'Corporate Accounts' },
      },
      {
        path: 'analytics',
        name: 'admin-analytics',
        component: () => import('../views/admin/AdminAnalyticsView.vue'),
        meta: { title: 'Analytics | SilverLake Car Rentals', pageTitle: 'Analytics' },
      },
      {
        path: 'support',
        name: 'admin-support',
        component: () => import('../views/admin/AdminSupportView.vue'),
        meta: { title: 'Support Tickets | SilverLake Car Rentals', pageTitle: 'Support Tickets' },
      },
    ],
  },
  // Catch-all 404
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('../views/NotFoundView.vue'),
    meta: { title: '404 Not Found | SilverLake Car Rentals' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior() {
    return { top: 0 }
  },
})

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (to.meta.requiresAuth && !auth.isAuthenticated) {
    if (to.name === 'book') trackEvent('login_required', { context: 'booking' })
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  if (to.meta.requiresStaff) {
    if (!auth.isAuthenticated) {
      return { name: 'login', query: { redirect: to.fullPath } }
    }
    if (!auth.user?.is_staff) {
      return { name: 'home' }
    }
  }
  if (to.meta.requiresDriver) {
    if (!auth.isAuthenticated) {
      return { name: 'login', query: { redirect: to.fullPath } }
    }
    if (!auth.user?.is_driver) {
      return { name: 'home' }
    }
  }
  return true
})

router.afterEach((to) => {
  // BlogPostView overrides this with the actual post's title/excerpt/cover image once it
  // loads - this just ensures every route starts from a sane, non-stale default first. `path`
  // (not fullPath) - the canonical/og:url shouldn't vary per query string, matching how search
  // engines treat ?foo=bar params as the same underlying page unless told otherwise.
  setPageMeta({
    title: to.meta.title,
    description: to.meta.description,
    url: `${window.location.origin}${to.path}`,
  })
  // Drop any JSON-LD block a previous route's own onMounted set (HomeView's AggregateRating,
  // VehicleDetailView's Product/Offer, FAQView's FAQPage) - each view sets only what applies to
  // it, so a stale block from wherever the user navigated from must never survive into the new
  // page. See utils/seo.js's own "ld-dynamic-" naming convention.
  clearAllDynamicStructuredData()
  trackPageView(to.fullPath, to.meta.title)
})

export default router
