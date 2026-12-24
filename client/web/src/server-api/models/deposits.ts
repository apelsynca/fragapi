import type { Currency } from '#/lib/money'
import type { TonTransaction } from './ton-transaction'

export interface Deposit {
  amount: number
  currency: Currency
  creditedAmount: number | null
  createdAt: string
  status: 'pending' | 'converting' | 'failed' | 'completed'
  tonTransaction: TonTransaction | null
}
