import type { Currency } from '#/lib/money'

export interface User {
  id: number
  firstName: string
  lastName: string | null
  username: string | null
  balance: number
  balanceCurrency: Currency
  owedBalance: number
}

export interface RevokeTokenResponse {
  success: boolean
  apiKey: string
}
