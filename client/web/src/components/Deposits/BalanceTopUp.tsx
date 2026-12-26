import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useServerFn } from '@tanstack/react-start'
import { CHAIN, useTonConnectUI, useTonWallet } from '@tonconnect/ui-react'
import { InfoIcon, LoaderIcon } from 'lucide-react'
import { toast } from 'sonner'
import GramQuote from './GramQuote'
import { Button } from '../ui/button'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '../ui/dialog'
import { Field, FieldGroup } from '../ui/field'
import { Input } from '../ui/input'
import { Label } from '../ui/label'
import { fetchDepositOptions, requestPayment } from '#/server-api/deposits'
import { currencyLabel, depositAmount } from '#/lib/money'
import type { Currency } from '#/lib/money'
import { m } from '#/paraglide/messages'

export default function BalanceTopUp() {
  const [tonConnectUI] = useTonConnectUI()
  const wallet = useTonWallet()
  const prepare = useServerFn(requestPayment)
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const [currency, setCurrency] = useState<Currency>('usdt')
  const [amount, setAmount] = useState('')
  const [loading, setLoading] = useState(false)
  const { data: options, isError } = useQuery({
    queryKey: ['deposit-options'],
    queryFn: () => fetchDepositOptions(),
    enabled: open,
  })

  if (!wallet) {
    return (
      <Button onClick={() => tonConnectUI.openModal()} className="w-full">
        {m.connect_wallet()}
      </Button>
    )
  }

  const account = wallet.account
  const usdt = currency === 'usdt'
  const min = usdt ? options?.minUsdt : options?.minTon
  const value = depositAmount(amount, currency)
  const valid = min !== undefined && value !== null && Number(value) >= min
  const mainnet = account.chain === CHAIN.MAINNET

  async function handlePayment() {
    if (loading || !valid || !mainnet) return
    setLoading(true)
    try {
      const message = await prepare({
        data: { amount, currency, owner: account.address },
      })
      // Do not sign a message prepared for a wallet that has since disconnected.
      if (
        tonConnectUI.account?.address !== account.address ||
        tonConnectUI.account.chain !== account.chain
      ) {
        toast.error(m.deposit_wallet_changed())
        return
      }
      await tonConnectUI.sendTransaction({
        messages: [message],
        validUntil: Math.floor(Date.now() / 1000) + 300,
        from: account.address,
        network: CHAIN.MAINNET,
      })
      setOpen(false)
      setAmount('')
      toast.success(m.deposit_submitted())
      // Wallet approval isn't a credit. Only show amounts returned by the API.
      void queryClient.invalidateQueries({ queryKey: ['deposits'] })
    } catch {
      toast.error(m.deposit_not_confirmed())
    } finally {
      setLoading(false)
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!loading) setOpen(next)
      }}
    >
      <DialogTrigger asChild>
        <Button className="w-full">{m.deposit()}</Button>
      </DialogTrigger>
      <DialogContent
        className="max-h-[90dvh] overflow-y-auto"
        showCloseButton={!loading}
      >
        <DialogHeader>
          <DialogTitle>{m.deposit_title()}</DialogTitle>
          <DialogDescription>{m.deposit_description()}</DialogDescription>
        </DialogHeader>
        <FieldGroup>
          <div
            className="grid grid-cols-2 gap-2"
            role="group"
            aria-label={m.deposit_currency()}
          >
            {(['usdt', 'ton'] as const).map((token) => (
              <Button
                key={token}
                variant={currency === token ? 'default' : 'outline'}
                type="button"
                aria-pressed={currency === token}
                disabled={loading}
                onClick={() => {
                  if (token !== currency) {
                    setCurrency(token)
                    setAmount('')
                  }
                }}
              >
                {currencyLabel[token]}
              </Button>
            ))}
          </div>
          <Field>
            <Label htmlFor="deposit-amount">
              {m.amount()} ({currencyLabel[currency]})
            </Label>
            <Input
              id="deposit-amount"
              inputMode="decimal"
              value={amount}
              disabled={loading}
              placeholder={min?.toString()}
              aria-describedby="deposit-hint"
              aria-invalid={!!amount && !valid}
              onChange={(e) => setAmount(e.target.value)}
            />
            <div
              className="text-sm text-muted-foreground space-y-1"
              id="deposit-hint"
              aria-live="polite"
            >
              {!mainnet ? (
                <p role="alert">{m.deposit_mainnet()}</p>
              ) : isError ? (
                <p role="alert">{m.deposit_unavailable()}</p>
              ) : (
                options &&
                min !== undefined && (
                  <>
                    <p
                      className={
                        amount && !valid ? 'text-destructive' : undefined
                      }
                    >
                      {m.deposit_limits({
                        min,
                        currency: currencyLabel[currency],
                        decimals: usdt ? 6 : 9,
                      })}
                    </p>
                    {usdt ? (
                      <p>{m.deposit_usdt_info({ gas: options.usdtGasTon })}</p>
                    ) : open && valid ? (
                      <GramQuote key={value} amount={value} />
                    ) : null}
                  </>
                )
              )}
            </div>
          </Field>
        </FieldGroup>
        <p className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          <InfoIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          {m.deposit_withdrawal_notice()}
        </p>
        <DialogFooter>
          <DialogClose asChild>
            <Button disabled={loading} variant="outline">
              {m.cancel()}
            </Button>
          </DialogClose>
          <Button
            type="button"
            onClick={handlePayment}
            disabled={loading || !valid || !mainnet || isError}
          >
            {loading && <LoaderIcon className="animate-spin" />}
            {m.deposit_short()}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
