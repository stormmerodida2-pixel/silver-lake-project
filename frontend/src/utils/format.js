// Turns 1 -> "1st", 2 -> "2nd", 3 -> "3rd", 4 -> "4th", 11-13 -> "11th"/"12th"/"13th" (the
// standard English exceptions), 21 -> "21st", etc. - mirrors Django's own humanize `ordinal`
// filter, which the PDF receipt template uses for the same "this was your Nth trip" note.
export function ordinal(n) {
  const remainder100 = n % 100
  if (remainder100 >= 11 && remainder100 <= 13) return `${n}th`
  switch (n % 10) {
    case 1:
      return `${n}st`
    case 2:
      return `${n}nd`
    case 3:
      return `${n}rd`
    default:
      return `${n}th`
  }
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

// 'YYYY-MM-DD' -> { day, month, year }, read as written: no Date object, so no timezone shift.
function parseIsoDate(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || '')
  if (!match) return null
  return { year: Number(match[1]), month: MONTHS[Number(match[2]) - 1], day: Number(match[3]) }
}

// '2027-10-19', '2027-10-22' -> '19 Oct – 22 Oct 2027'. The year is shown once unless the trip
// crosses New Year ('28 Dec 2026 – 2 Jan 2027'); a one-day trip is just '19 Oct 2027'. Anything
// that isn't a date is shown as it came.
export function formatDateRange(start, end) {
  const a = parseIsoDate(start)
  const b = parseIsoDate(end)
  if (!a || !b) return [start, end].filter(Boolean).join(' – ')
  if (start.slice(0, 10) === end.slice(0, 10)) return `${a.day} ${a.month} ${a.year}`
  const first = a.year === b.year ? `${a.day} ${a.month}` : `${a.day} ${a.month} ${a.year}`
  return `${first} – ${b.day} ${b.month} ${b.year}`
}
