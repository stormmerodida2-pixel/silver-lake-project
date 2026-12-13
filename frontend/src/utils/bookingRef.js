// How a booking is named to people: 'SL-0042'. Same format as Booking.reference on the server.
export function bookingRef(id) {
  if (id === null || id === undefined || id === '') return ''
  return `SL-${String(id).padStart(4, '0')}`
}
