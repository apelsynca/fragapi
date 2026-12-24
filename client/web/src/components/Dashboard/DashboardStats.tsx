import { useSuspenseQuery } from '@tanstack/react-query'
import { Clock3Icon } from 'lucide-react'
import DashboardStatsCard from './DashboardStatsCard'
import BalanceTopUp from '#/components/Deposits/BalanceTopUp'
import { formatBalance } from '#/lib/money'
import { transactionsStatsOptions, userMeOptions } from '#/lib/queries'
import { m } from '#/paraglide/messages'

export default function DashboardStats() {
  const { data: user } = useSuspenseQuery(userMeOptions())
  const { data: stats } = useSuspenseQuery(
    transactionsStatsOptions(user.balanceCurrency),
  )
  const currency = user.balanceCurrency
  const migrated = currency === 'usdt'

  return (
    <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
      <DashboardStatsCard
        name={migrated ? m.stats_balance() : m.stats_legacy_balance()}
        amount={user.balance}
        currency={currency}
      >
        {migrated ? <BalanceTopUp /> : m.stats_migrating()}
      </DashboardStatsCard>
      {user.owedBalance > 0 && (
        <aside
          className="col-span-full rounded-xl border border-amber-500/30 bg-amber-500/5 p-4 sm:order-last"
          aria-live="polite"
        >
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 font-medium text-amber-900 dark:text-amber-300">
            <span className="inline-flex items-center gap-2">
              <Clock3Icon className="size-4" aria-hidden />
              {m.stats_owed()}
            </span>
            <strong className="tabular-nums">
              {formatBalance(user.owedBalance, 'usdt')}
            </strong>
          </div>
          <p className="mt-1 text-sm text-muted-foreground">
            {m.stats_owed_description()}
          </p>
        </aside>
      )}
      <DashboardStatsCard
        name={m.stats_spend()}
        amount={stats.totalSpend}
        currency={currency}
      >
        {m.stats_all_time()}
      </DashboardStatsCard>
      <DashboardStatsCard
        name={m.stats_stars_spend()}
        amount={stats.starsTotalSpend}
        currency={currency}
      >
        {m.stats_all_time()}
      </DashboardStatsCard>
      <DashboardStatsCard
        name={m.stats_premium_spend()}
        amount={stats.premiumTotalSpend}
        currency={currency}
      >
        {m.stats_all_time()}
      </DashboardStatsCard>
    </div>
  )
}
