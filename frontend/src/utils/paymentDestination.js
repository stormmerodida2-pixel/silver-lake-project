// Where a booking's money goes, as the API reports it (booking.payment_destination - see
// payments/pay_accounts.py): the car owner's own Paybill / bank account / Till / M-Pesa number
// when the booking pays them directly, otherwise SilverLake's account. Shared by every page
// that tells a customer how to pay, so the wording is the same everywhere.
// SilverLake's own account (as entered in Admin > M-Pesa (Daraja)), for a page that has no
// booking loaded yet. `paybill` comes from usePaymentConfig().
export function platformDestination(paybill) {
  return {
    kind: paybill.account ? 'bank' : 'paybill',
    paybill_number: paybill.number,
    account_number: paybill.account,
    bank_name: paybill.bank,
    till_number: '',
    phone_number: '',
    account_name: '',
    owner_name: '',
    to_owner: false,
    can_prompt: true,
  }
}

function localPhone(phone) {
  return phone && phone.startsWith('254') ? `0${phone.slice(3)}` : phone || ''
}

// Everything a page needs to show for one destination.
export function describeDestination(d) {
  const payee = d.to_owner ? d.owner_name || "the car's owner" : 'SilverLake Car Rentals'
  if (d.kind === 'till') {
    return {
      title: d.to_owner ? `Pay ${payee} directly` : 'Pay by M-Pesa Till',
      how: 'On M-Pesa, choose Lipa na M-Pesa → Buy Goods and Services:',
      rows: [['Till', d.till_number]],
      short: `Till ${d.till_number}`,
      payee,
      accountName: d.account_name,
    }
  }
  if (d.kind === 'phone') {
    return {
      title: `Pay ${payee} directly`,
      how: 'On M-Pesa, choose Send Money to:',
      rows: [['M-Pesa number', localPhone(d.phone_number)]],
      short: `M-Pesa ${localPhone(d.phone_number)}`,
      payee,
      accountName: d.account_name,
    }
  }
  // SilverLake's own details before an admin has entered them (Admin > M-Pesa (Daraja)).
  if (!d.paybill_number) {
    return {
      notSetUp: true,
      title: '',
      how: '',
      rows: [],
      short: 'the account shown on the payment page',
      payee,
      accountName: '',
    }
  }
  const rows = [['Paybill', d.paybill_number]]
  if (d.account_number) rows.push(['Account No', d.account_number])
  const bank = d.kind === 'bank' && d.bank_name ? `, or transfer from your bank to ${d.bank_name}` : ''
  return {
    title: d.to_owner ? `Pay ${payee} directly` : 'Pay via M-Pesa Paybill / Bank',
    how: `On M-Pesa, choose Lipa na M-Pesa → Pay Bill${bank}:`,
    rows,
    short: `Paybill ${d.paybill_number}${d.account_number ? `, account ${d.account_number}` : ''}`,
    payee,
    accountName: d.account_name,
  }
}

// The label for the "pay from the M-Pesa menu yourself" option, matching where the money goes.
export function manualMethodLabel(d, fallback) {
  if (d?.kind === 'till') return 'M-Pesa Till'
  if (d?.kind === 'phone') return 'M-Pesa Send Money'
  return fallback
}
