import type { ReactNode } from 'react'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '#/components/ui/card'
import { formatBalance } from '#/lib/money'
import type { Currency } from '#/lib/money'

interface DashboardStatsCardProps {
  name: string
  amount: number
  currency: Currency
  children: ReactNode
}

export default function DashboardStatsCard({
  name,
  amount,
  currency,
  children,
}: DashboardStatsCardProps) {
  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardDescription>{name}</CardDescription>
        <CardTitle className="text-xl font-semibold tabular-nums [overflow-wrap:anywhere] @[240px]/card-header:text-2xl">
          {formatBalance(amount, currency)}
        </CardTitle>
      </CardHeader>
      <CardContent className="mt-auto text-sm text-muted-foreground">
        {children}
      </CardContent>
    </Card>
  )
}
