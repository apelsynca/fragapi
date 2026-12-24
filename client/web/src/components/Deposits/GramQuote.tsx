import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Skeleton } from '../ui/skeleton'
import { formatMoney } from '#/lib/money'
import { m } from '#/paraglide/messages'
import { fetchGramQuote } from '#/server-api/deposits'

// The parent keys this component by normalized amount, resetting the debounce
// and discarding the previous estimate immediately when the amount changes.
export default function GramQuote({ amount }: { amount: string }) {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), 400)
    return () => clearTimeout(timer)
  }, [])

  const quote = useQuery({
    queryKey: ['gram-quote', amount],
    queryFn: () => fetchGramQuote({ data: amount }),
    enabled: ready,
    refetchInterval: 30_000,
    staleTime: 30_000,
    gcTime: 0,
    retry: false,
  })

  if (quote.isError) return <p>{m.deposit_quote_unavailable()}</p>
  if (!ready || !quote.data || quote.isStale) {
    return (
      <Skeleton className="h-24 w-full">
        <span className="sr-only">{m.deposit_quote_loading()}</span>
      </Skeleton>
    )
  }

  const { estimatedCredit, exchangeRate, estimatedFee } = quote.data
  return (
    <div className="bg-muted/50 mt-2 space-y-2 rounded-lg p-3 tabular-nums">
      <div>
        <p>{m.deposit_quote_credit()}</p>
        <p className="text-foreground text-xl font-semibold">
          ≈ {formatMoney(estimatedCredit, 'usdt')}
        </p>
      </div>
      <dl className="space-y-1 text-xs">
        <div className="flex flex-wrap justify-between gap-x-2">
          <dt>{m.deposit_quote_rate()}</dt>
          <dd>1 GRAM ≈ {formatMoney(exchangeRate, 'usdt')}</dd>
        </div>
        <div className="flex flex-wrap justify-between gap-x-2">
          <dt>{m.deposit_quote_fee()}</dt>
          <dd>{formatMoney(estimatedFee, 'usdt')}</dd>
        </div>
      </dl>
      <p className="text-xs">{m.deposit_quote_note()}</p>
    </div>
  )
}
