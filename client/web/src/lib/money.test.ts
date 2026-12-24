import { expect, it } from 'vitest'
import { depositAmount, formatBalance, formatMoney } from './money'

it('rounds dashboard balances to two decimal places', () => {
  expect(formatBalance(1, 'usdt')).toBe('1.00 USDT')
  expect(formatBalance(0.0000001, 'ton')).toBe('0.00 GRAM')
  expect(formatBalance(1.005, 'usdt')).toBe('1.01 USDT')
})

it('keeps micro-USDT, GRAM precision and sub-cent fees visible', () => {
  expect(formatMoney(1, 'usdt')).toBe('1.00 USDT')
  expect(formatMoney(0.000001, 'usdt')).toBe('0.000001 USDT')
  expect(formatMoney(1.000000001, 'ton')).toBe('1.000000001 GRAM')
  expect(formatMoney(0.1 + 0.2, 'usdt')).toBe('0.30 USDT')
})

it('accepts a decimal comma and enforces token precision', () => {
  expect(depositAmount('1,000001', 'usdt')).toBe('1.000001')
  expect(depositAmount('1.000000001', 'ton')).toBe('1.000000001')
  expect(depositAmount('1.000000001', 'usdt')).toBeNull()
  expect(depositAmount('1.0000000001', 'ton')).toBeNull()
})

it.each([
  '',
  '0',
  '-1',
  '1e8',
  '1.2.3',
  'Infinity',
  'NaN',
  '1,2.4',
  '9999999999999',
])('rejects invalid input %s', (input) => {
  expect(depositAmount(input, 'usdt')).toBeNull()
})
