import { toast } from 'sonner'
import { useState } from 'react'
import { InfoIcon, LoaderIcon } from 'lucide-react'
import { useServerFn } from '@tanstack/react-start'
import { useTonConnectUI, useTonWallet } from '@tonconnect/ui-react'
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
import { requestTonPayment as requestTonPaymentFn } from '#/server-api/deposits'
import { m } from '#/paraglide/messages'

export default function BalanceTopUp() {
  const [tonConnectUI] = useTonConnectUI()
  const wallet = useTonWallet()

  const requestTonPayment = useServerFn(requestTonPaymentFn)

  const [amount, setAmount] = useState<string>('')
  const [loading, setLoading] = useState<boolean>(false)

  const handlePayment = async () => {
    if (wallet === null) {
      tonConnectUI.openModal()
      return
    }

    setLoading(true)

    const numAmount = parseFloat(amount)
    if (!amount || isNaN(numAmount) || numAmount < 0.1) {
      toast.error(m.deposit_enter_right_amount(), {
        richColors: true,
      })
      return
    }

    try {
      const message = await requestTonPayment({ data: numAmount })

      await tonConnectUI.sendTransaction({
        messages: [message],
        validUntil: Math.floor(Date.now() / 1000) + 300,
        from: wallet.account.address,
      })
    } catch (e: any) {
      console.error(e)
      toast.error(e.message || 'Payment failed')
    } finally {
      setLoading(false)
    }
  }

  if (wallet === null) {
    return (
      <Button onClick={() => tonConnectUI.openModal()} className="w-full">
        {m.connect_wallet()}
      </Button>
    )
  }

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button className="w-full">{m.deposit()}</Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{m.deposit_title()}</DialogTitle>
          <DialogDescription>{m.deposit_description()}</DialogDescription>
        </DialogHeader>
        <FieldGroup>
          <Field>
            <Label htmlFor="amount-1">{m.amount()}</Label>
            <Input
              id="amount-1"
              name="name"
              placeholder="5"
              value={amount}
              onChange={(e) => {
                setAmount(e.target.value.replace(/[^0-9.]/g, ''))
              }}
            />
          </Field>
        </FieldGroup>
        <p className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200">
          <InfoIcon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          {m.deposit_withdrawal_notice()}
        </p>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">{m.cancel()}</Button>
          </DialogClose>
          <Button
            className="min-w-24"
            type="button"
            onClick={handlePayment}
            disabled={loading}
          >
            {loading ? <LoaderIcon /> : m.deposit_short()}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
