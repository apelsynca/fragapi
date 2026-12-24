import type { ColumnDef } from '@tanstack/react-table'
import {
  ArrowRightIcon,
  CopyIcon,
  ExternalLinkIcon,
  MoreHorizontalIcon,
} from 'lucide-react'
import { toast } from 'sonner'
import { m } from '#/paraglide/messages'
import type { Deposit } from '#/server-api/models/deposits'
import { formatMoney } from '#/lib/money'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from '../ui/dropdown-menu'
import { Button } from '../ui/button'

function credit(deposit: Deposit) {
  switch (deposit.status) {
    case 'pending':
      return m.deposit_pending()
    case 'converting':
      return m.deposit_converting()
    case 'failed':
      return <span className="text-destructive">{m.deposit_failed()}</span>
    case 'completed':
      // Pre-cutover GRAM deposits have no USDT credit.
      if (deposit.creditedAmount === null) return m.deposit_legacy()
      return (
        <span className="font-medium text-emerald-700 dark:text-emerald-300">
          +{formatMoney(deposit.creditedAmount, 'usdt')}
        </span>
      )
  }
}

export const columns: ColumnDef<Deposit>[] = [
  {
    id: 'conversion',
    header: () => `${m.deposit_sent()} → ${m.deposit_credited()}`,
    cell: ({ row: { original: deposit } }) => (
      <div className="flex items-center gap-2 tabular-nums">
        <span>{formatMoney(deposit.amount, deposit.currency)}</span>
        <ArrowRightIcon
          className="text-muted-foreground size-3.5"
          aria-hidden
        />
        {credit(deposit)}
      </div>
    ),
  },
  {
    id: 'createdAt',
    header: () => m.created_at(),
    cell: ({ row }) => new Date(row.original.createdAt).toLocaleString(),
  },
  {
    id: 'actions',
    cell: ({ row }) => {
      const hash = row.original.tonTransaction?.hash
      if (!hash) return null

      return (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" className="h-8 w-8 p-0">
              <span className="sr-only">{m.actions()}</span>
              <MoreHorizontalIcon className="h-4 w-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuLabel>{m.actions()}</DropdownMenuLabel>
            <DropdownMenuItem asChild>
              <a
                href={`https://tonscan.org/tx/${hash}`}
                target="_blank"
                rel="noreferrer noopener"
              >
                <ExternalLinkIcon /> Scan
              </a>
            </DropdownMenuItem>
            <DropdownMenuItem
              onClick={() => {
                navigator.clipboard.writeText(hash)
                toast.success(m.copied_transaction_hash())
              }}
            >
              <CopyIcon /> {m.copy_hash()}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )
    },
  },
]
