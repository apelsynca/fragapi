import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import DashboardStats from './DashboardStats'
import { DataTable } from '../DataTable'
import { columns } from '../Deposits/columns'
import { m } from '#/paraglide/messages'

const mocks = vi.hoisted(() => ({
  account: { address: '0:' + 'a'.repeat(64), chain: '-239' },
  tonEnabled: true,
  prepare: vi.fn(),
  send: vi.fn(),
}))
vi.mock('@tonconnect/ui-react', () => ({
  CHAIN: { MAINNET: '-239' },
  useTonWallet: () => ({ account: mocks.account }),
  useTonConnectUI: () => [
    {
      get account() {
        return mocks.account
      },
      sendTransaction: mocks.send,
    },
  ],
}))
vi.mock('@tanstack/react-start', () => ({ useServerFn: (fn: unknown) => fn }))
vi.mock('#/server-api/deposits', () => ({
  fetchDepositOptions: () => ({
    tonEnabled: mocks.tonEnabled,
    minUsdt: 2,
    minTon: 0.5,
    usdtGasTon: 0.05,
  }),
  requestPayment: mocks.prepare,
}))
vi.mock('#/lib/queries', () => ({
  userMeOptions: () => ({ queryKey: ['me'] }),
  transactionsStatsOptions: (currency: string) => ({
    queryKey: ['stats', currency],
  }),
}))

beforeEach(() => {
  vi.clearAllMocks()
  mocks.tonEnabled = true
  mocks.account = { address: '0:' + 'a'.repeat(64), chain: '-239' }
})
afterEach(cleanup)

function dashboard(owedBalance = 0, balanceCurrency = 'usdt') {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: Infinity,
        queryFn: () => {
          throw new Error('Missing query fixture')
        },
      },
    },
  })
  client.setQueryData(['me'], { balance: 3, balanceCurrency, owedBalance })
  client.setQueryData(['stats', balanceCurrency], {
    totalSpend: 10,
    starsTotalSpend: 8,
    premiumTotalSpend: 2,
  })
  render(
    <QueryClientProvider client={client}>
      <DashboardStats />
    </QueryClientProvider>,
  )
  return client
}

it('keeps owed funds out of the available balance and hides them after restoration', async () => {
  const client = dashboard(0.000001)
  expect(screen.getByText('3.00 USDT')).toBeTruthy()
  expect(screen.getByText('0.000001 USDT')).toBeTruthy()
  expect(screen.getByText('10.00 USDT')).toBeTruthy()
  client.setQueryData(['me'], {
    balance: 3.000001,
    balanceCurrency: 'usdt',
    owedBalance: 0,
  })
  await screen.findByText('3.000001 USDT')
  expect(screen.queryByText(m.stats_owed())).toBeNull()
})

it('does not present legacy TON as spendable USDT', () => {
  dashboard(0, 'ton')
  expect(screen.getByText('3.00 TON')).toBeTruthy()
  expect(screen.queryByText(m.deposit())).toBeNull()
})

it('replaces cached TON spending totals when the account moves to USDT', async () => {
  const client = dashboard(0, 'ton')
  expect(screen.getByText('10.00 TON')).toBeTruthy()
  client.setQueryData(['stats', 'usdt'], {
    totalSpend: 15,
    starsTotalSpend: 12,
    premiumTotalSpend: 3,
  })
  client.setQueryData(['me'], {
    balance: 0,
    balanceCurrency: 'usdt',
    owedBalance: 4.5,
  })
  await screen.findByText('15.00 USDT')
  expect(screen.queryByText('10.00 USDT')).toBeNull()
})

it('uses only recorded credits and distinguishes missing credits from zero', () => {
  const deposit = {
    amount: 2,
    currency: 'ton',
    status: 'completed',
    creditedAmount: null,
    tonTransaction: null,
    createdAt: '2026-01-01',
  } as const
  render(
    <DataTable
      columns={columns}
      data={[
        deposit,
        { ...deposit, creditedAmount: 0 },
        { ...deposit, creditedAmount: 4.500001 },
        { ...deposit, status: 'converting' },
        { ...deposit, status: 'failed' },
      ]}
    />,
  )
  expect(screen.getByText('+4.500001 USDT')).toBeTruthy()
  expect(screen.getByText('+0.00 USDT')).toBeTruthy()
  expect(screen.getByText(m.deposit_legacy())).toBeTruthy()
  expect(screen.getByText(m.deposit_converting())).toBeTruthy()
  expect(screen.getByText(m.deposit_failed())).toBeTruthy()
})

async function openDeposit() {
  dashboard()
  fireEvent.click(screen.getByText(m.deposit()))
  await screen.findByText(m.deposit_usdt_info({ gas: 0.05 }))
  return {
    input: screen.getByRole('textbox'),
    submit: screen.getByText(m.deposit_short()),
  }
}

it.each(['ton', 'usdt'])(
  'sends the prepared %s message from the connected wallet',
  async (currency) => {
    const { input, submit } = await openDeposit()
    const message = {
      address: 'contract',
      amount: '50000000',
      payload: 'payload',
    }
    mocks.prepare.mockResolvedValueOnce(message)
    fireEvent.change(input, { target: { value: '1' } })
    expect(submit.hasAttribute('disabled')).toBe(true)
    fireEvent.click(screen.getByText(currency.toUpperCase()))
    const amount = currency === 'ton' ? '0.500000001' : '2.000001'
    fireEvent.change(input, { target: { value: amount } })
    fireEvent.click(submit)
    await waitFor(() => expect(mocks.send).toHaveBeenCalledOnce())
    expect(mocks.prepare).toHaveBeenCalledWith({
      data: { amount, currency, owner: mocks.account.address },
    })
    expect(mocks.send).toHaveBeenCalledWith(
      expect.objectContaining({
        messages: [message],
        from: mocks.account.address,
        network: '-239',
      }),
    )
    expect(screen.getByText('3.00 USDT')).toBeTruthy()
  },
)

it('does not sign after a wallet switch', async () => {
  const { input, submit } = await openDeposit()
  mocks.prepare.mockImplementationOnce(() => {
    mocks.account = { ...mocks.account, address: '0:' + 'b'.repeat(64) }
    return { address: 'contract', amount: '50000000', payload: 'payload' }
  })
  fireEvent.change(input, { target: { value: '5' } })
  fireEvent.click(submit)
  await waitFor(() => expect(submit.hasAttribute('disabled')).toBe(false))
  expect(mocks.prepare).toHaveBeenCalledOnce()
  expect(mocks.send).not.toHaveBeenCalled()
})

it('keeps USDT deposits available when TON swaps are disabled', async () => {
  mocks.tonEnabled = false
  const { input, submit } = await openDeposit()
  expect(screen.getByText('TON').hasAttribute('disabled')).toBe(true)
  fireEvent.change(input, { target: { value: '5' } })
  expect(submit.hasAttribute('disabled')).toBe(false)
})
