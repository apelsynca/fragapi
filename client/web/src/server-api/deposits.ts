import { createServerFn } from '@tanstack/react-start'
import { apiRequest } from './request'
import { verifySession } from '../lib/auth'
import type { TonConnectMessage } from '#/server-api/models/message'
import type { ListResource } from './models/misc'
import type { Deposit } from './models/deposits'
import { depositAmount } from '#/lib/money'

interface DepositOptions {
  minUsdt: number
  minTon: number
  usdtGasTon: number
}

export const fetchDepositOptions = createServerFn({ method: 'GET' }).handler(
  async () => {
    const token = await verifySession()
    return apiRequest<DepositOptions>({
      method: 'GET',
      endpoint: '/deposits/options',
      token,
    })
  },
)

interface GramDepositQuote {
  amount: number
  exchangeRate: number
  estimatedAmount: number
  estimatedFee: number
  estimatedCredit: number
}

export const fetchGramQuote = createServerFn({ method: 'GET' })
  .validator((amount: string) => {
    const value = depositAmount(amount, 'ton')
    if (!value) throw new Error('Invalid GRAM amount')
    return value
  })
  .handler(async ({ data }) => {
    const token = await verifySession()
    return apiRequest<GramDepositQuote>({
      method: 'GET',
      endpoint: `/deposits/ton/quote?amount=${data}`,
      token,
    })
  })

interface PaymentRequest {
  amount: string
  currency: string
  owner: string
}

export const requestPayment = createServerFn({ method: 'POST' })
  .validator(({ amount, currency, owner }: PaymentRequest) => {
    if (currency !== 'ton' && currency !== 'usdt')
      throw new Error('Unsupported currency')
    const value = depositAmount(amount, currency)
    if (!value || !/^0:[0-9a-f]{64}$/i.test(owner))
      throw new Error('Invalid deposit')
    return { amount: value, currency, owner }
  })
  .handler(async ({ data }) => {
    const token = await verifySession()
    const params = new URLSearchParams({ amount: data.amount })
    const usdt = data.currency === 'usdt'
    if (usdt) params.set('owner', data.owner)
    return apiRequest<TonConnectMessage>({
      method: 'POST',
      endpoint: `/deposits/${usdt ? 'usdt/tonconnect' : 'ton'}?${params}`,
      token,
    })
  })

export const fetchDeposits = createServerFn({ method: 'GET' })
  .validator((page: number) => page)
  .handler(async ({ data: page }) => {
    const token = await verifySession()

    return await apiRequest<ListResource<Deposit>>({
      method: 'GET',
      endpoint: `/deposits/?page=${page}`,
      token,
    })
  })
