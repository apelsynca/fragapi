export type Currency = 'usdt' | 'ton'

const summaryAmount = new Intl.NumberFormat('en-US', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  useGrouping: false,
})

export function formatBalance(amount: number, currency: Currency) {
  return `${summaryAmount.format(amount)} ${currency.toUpperCase()}`
}

// Keep micro-USDT, nano-TON and sub-cent purchase fees visible.
export function formatMoney(amount: number, currency: Currency) {
  const value = amount.toFixed(9).replace(/(\.\d{2}.*?)0+$/, '$1')
  return `${value} ${currency.toUpperCase()}`
}

// Accept a decimal comma too, but never silently strip or truncate digits.
export function depositAmount(input: string, currency: Currency) {
  const text = input.trim().replace(',', '.')
  const decimals = currency === 'usdt' ? 6 : 9
  if (!/^\d{1,15}(?:\.\d+)?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  if (fraction.length > decimals) return null
  const units = BigInt(whole + fraction.padEnd(decimals, '0'))
  if (units <= 0n || units > BigInt(Number.MAX_SAFE_INTEGER)) return null
  const normalized = `${Number(whole)}.${fraction.padEnd(decimals, '0')}`
  // The deposit API stores the input as a float. Reject lossy conversions.
  return Number(text).toFixed(decimals) === normalized ? normalized : null
}
