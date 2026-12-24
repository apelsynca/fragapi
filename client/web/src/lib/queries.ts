import { queryOptions } from '@tanstack/react-query'
import type { Currency } from '#/lib/money'
import { fetchMe } from '#/server-api/user'
import {
  fetchTransactionsChart,
  fetchTransactionsPage,
  fetchTransactionsStats,
} from '#/server-api/transactions'
import { fetchApiTokens } from '#/server-api/api-tokens'
import { fetchDeposits } from '#/server-api/deposits'
import { fetchStatsTotals } from '#/server-api/stats'

export const userMeOptions = () =>
  queryOptions({
    queryKey: ['users', 'me'],
    queryFn: () => fetchMe(),
    refetchInterval: 30_000,
  })

export const transactionsListOptions = (page: number) =>
  queryOptions({
    queryKey: ['transactions', 'list', page],
    queryFn: () =>
      fetchTransactionsPage({ data: { page, sorting: '-created_at' } }),
  })

export const transactionsStatsOptions = (currency: Currency) =>
  queryOptions({
    queryKey: ['transactions', 'stats', currency],
    queryFn: () => fetchTransactionsStats(),
  })

export const transactionChartOptions = (currency: Currency) =>
  queryOptions({
    queryKey: ['transactions', 'chart', currency],
    queryFn: () => fetchTransactionsChart(),
  })

export const apiTokensOptions = () =>
  queryOptions({
    queryKey: ['api-tokens'],
    queryFn: () => fetchApiTokens(),
  })

export const depositsOptions = (page: number) =>
  queryOptions({
    queryKey: ['deposits', page],
    queryFn: () => fetchDeposits({ data: page }),
    refetchInterval: ({ state }) =>
      state.data?.items.some((item) => item.status === 'converting')
        ? 5000
        : 30_000,
  })

export const statsTotalsOptions = () =>
  queryOptions({
    queryKey: ['stats', 'totals'],
    queryFn: () => fetchStatsTotals(),
    refetchInterval: 30_000,
  })
