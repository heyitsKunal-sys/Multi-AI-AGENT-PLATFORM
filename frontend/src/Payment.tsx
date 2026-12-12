import { useEffect, useRef, useState } from 'react'
import type { User } from 'firebase/auth'
import { Check, Coins, LoaderCircle, X } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { plans } from './plans'
import type { PlanId } from './plans'
import { apiUrl } from './api'

type BillingAccount = {
  plan_id: PlanId
  credits: number
}

type OrderCheckout = {
  order_id: string
  plan_id: PlanId
  amount: number
  currency: string
  account: BillingAccount
}

type PaymentStatus =
  | 'loading'
  | 'ready'
  | 'checkout'
  | 'awaiting'
  | 'cancelled'
  | 'failure'
  | 'success'

type RazorpayResponse = {
  razorpay_payment_id: string
  razorpay_order_id: string
  razorpay_signature: string
}

declare global {
  interface Window {
    Razorpay?: new (options: {
      key: string
      order_id: string
      name: string
      description: string
      prefill: { email?: string }
      theme: { color: string }
      handler: (response: RazorpayResponse) => void
      modal: { ondismiss: () => void }
      payment: { failed: () => void }
    }) => { open: () => void }
  }
}

let checkoutScriptPromise: Promise<void> | null = null

function loadCheckoutScript(): Promise<void> {
  if (window.Razorpay) return Promise.resolve()
  if (checkoutScriptPromise) return checkoutScriptPromise

  checkoutScriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://checkout.razorpay.com/v1/checkout.js'
    script.async = true
    script.onload = () => resolve()
    script.onerror = () => reject(new Error('Could not load Razorpay Checkout.'))
    document.head.append(script)
  })

  return checkoutScriptPromise
}

async function billingRequest<T>(
  user: User,
  path: string,
  body?: unknown,
): Promise<T> {
  const token = await user.getIdToken()
  const response = await fetch(apiUrl(path), {
    method: body === undefined ? 'GET' : 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  })
  const data = await response.json().catch(() => null)

  if (!response.ok) {
    throw new Error(
      typeof data?.detail === 'string'
        ? data.detail
        : 'Could not complete the billing request.',
    )
  }

  return data as T
}

export default function PaymentPage({
  user,
  selectedPlan,
  embedded,
  onClose,
  onAccountUpdated,
}: {
  user: User
  selectedPlan: PlanId
  embedded: boolean
  onClose: () => void
  onAccountUpdated: (account: BillingAccount) => void
}) {
  const [planId, setPlanId] = useState<PlanId>(selectedPlan)
  const [account, setAccount] = useState<BillingAccount | null>(null)
  const [status, setStatus] = useState<PaymentStatus>('loading')
  const [error, setError] = useState('')
  const [isCreating, setIsCreating] = useState(false)
  const activeRequest = useRef(false)

  useEffect(() => {
    const controller = new AbortController()

    async function loadAccount() {
      try {
        const result = await billingRequest<BillingAccount>(user, '/billing/status')
        if (!controller.signal.aborted) {
          setAccount(result)
          onAccountUpdated(result)
          setStatus('ready')
        }
      } catch (requestError) {
        if (!controller.signal.aborted) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : 'Could not load your plan.',
          )
          setStatus('failure')
        }
      }
    }

    void loadAccount()
    return () => controller.abort()
  }, [user, onAccountUpdated])

  async function verifyPayment(response: RazorpayResponse) {
    setStatus('awaiting')
    setError('')
    try {
      const updated = await billingRequest<BillingAccount>(
        user,
        '/billing/verify',
        response,
      )
      setAccount(updated)
      onAccountUpdated(updated)
      setStatus('success')
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Payment verification failed. Refresh the page and try a new checkout.',
      )
      setStatus('failure')
    }
  }

  async function startCheckout() {
    if (activeRequest.current) return
    activeRequest.current = true
    setIsCreating(true)
    setError('')

    try {
      const checkout = await billingRequest<OrderCheckout | BillingAccount>(
        user,
        '/billing/order',
        { plan_id: planId },
      )

      if ('credits' in checkout) {
        setAccount(checkout)
        onAccountUpdated(checkout)
        setStatus('success')
        return
      }

      const keyId = import.meta.env.VITE_RAZORPAY_KEY_ID as string | undefined
      if (!keyId) {
        throw new Error('Razorpay Checkout is not configured.')
      }

      await loadCheckoutScript()
      setStatus('checkout')
      const razorpay = new window.Razorpay!({
        key: keyId,
        order_id: checkout.order_id,
        name: 'BenchWork',
        description: `${plans.find((plan) => plan.id === planId)?.name ?? 'BenchWork'} monthly plan`,
        prefill: { email: user.email ?? undefined },
        theme: { color: '#2563eb' },
        handler: (response) => {
          void verifyPayment(response)
        },
        modal: {
          ondismiss: () => {
            sessionStorage.removeItem('benchwork.pendingRoute')
            sessionStorage.removeItem('benchwork.pendingPlan')
            setStatus('cancelled')
          },
        },
        payment: {
          failed: () => {
            sessionStorage.removeItem('benchwork.pendingRoute')
            sessionStorage.removeItem('benchwork.pendingPlan')
            setError('Payment failed. Your plan and credits are unchanged.')
            setStatus('failure')
          },
        },
      })
      razorpay.open()
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Could not start checkout.',
      )
      setStatus('failure')
    } finally {
      activeRequest.current = false
      setIsCreating(false)
    }
  }

  const content = (
    <div className="relative mx-auto w-full max-w-6xl px-5 py-8 sm:px-8 sm:py-12">
      <div className="mb-8 flex items-start justify-between gap-4">
        <div>
          <p className="text-sm font-medium text-blue-300">Plans and pricing</p>
          <h1 className="mt-2 text-3xl font-semibold tracking-tight text-white sm:text-4xl">
            Choose your BenchWork plan
          </h1>
          <p className="mt-3 text-sm text-zinc-400">
            Your current balance is managed securely by BenchWork.
          </p>
        </div>
        <Button
          variant="ghost"
          size="icon"
          onClick={onClose}
          aria-label="Close plans and pricing"
          title="Close"
        >
          <X className="size-5" />
        </Button>
      </div>

      <div className="mb-6 flex items-center gap-3 rounded-xl border border-white/10 bg-white/[0.035] px-4 py-3">
        <Coins className="size-5 text-blue-300" />
        <div>
          <p className="text-sm text-zinc-400">Current plan and credit balance</p>
          <p className="font-medium text-white">
            {account
              ? `${plans.find((plan) => plan.id === account.plan_id)?.name ?? account.plan_id} · ${account.credits.toLocaleString()} credits`
              : 'Loading account…'}
          </p>
        </div>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        {plans.map((plan) => (
          <Card
            className={`bg-[#0d1016] ${
              planId === plan.id
                ? 'border-blue-500/70'
                : plan.featured
                  ? 'border-blue-500/40'
                  : 'border-white/8'
            }`}
            key={plan.id}
          >
            <CardHeader>
              <div className="flex items-center justify-between gap-3">
                <CardTitle className="text-white">{plan.name}</CardTitle>
                {plan.featured && (
                  <span className="rounded-full bg-blue-500/15 px-2 py-1 text-[10px] font-medium text-blue-300">
                    MOST POPULAR
                  </span>
                )}
              </div>
              <CardDescription className="text-zinc-400">{plan.description}</CardDescription>
              <p className="pt-5 text-4xl font-semibold tracking-tight text-white">
                {plan.price}
                {/* <span className="text-sm font-normal text-zinc-500"> / month</span> */}
              </p>
            </CardHeader>
            <CardContent>
              <ul className="space-y-3 text-sm text-zinc-300">
                {plan.features.map((feature) => (
                  <li className="flex items-center gap-2" key={feature}>
                    <Check className="size-4 text-blue-400" /> {feature}
                  </li>
                ))}
              </ul>
              <Button
                className={`mt-7 w-full ${
                  plan.featured ? 'bg-blue-600 text-white hover:bg-blue-500' : ''
                }`}
                variant={plan.featured ? 'default' : 'outline'}
                disabled={isCreating || status === 'loading'}
                onClick={() => setPlanId(plan.id)}
              >
                {planId === plan.id ? 'Selected' : plan.cta}
              </Button>
            </CardContent>
          </Card>
        ))}
      </div>

      {error && (
        <p className="mt-6 rounded-lg border border-red-500/20 bg-red-500/10 px-4 py-3 text-sm text-red-200" role="alert">
          {error}
        </p>
      )}

      {status === 'cancelled' && (
        <p className="mt-6 text-sm text-zinc-300" role="status">
          Checkout was cancelled. Your plan and credits are unchanged.
        </p>
      )}
      {status === 'checkout' && (
        <p className="mt-6 text-sm text-zinc-300" role="status">
          Razorpay Checkout is open. Complete or cancel the checkout to continue.
        </p>
      )}
      {status === 'awaiting' && (
        <p className="mt-6 flex items-center gap-2 text-sm text-blue-200" role="status">
          <LoaderCircle className="size-4 animate-spin" /> Awaiting payment verification…
        </p>
      )}
      {status === 'success' && (
        <p className="mt-6 text-sm text-emerald-300" role="status">
          Your plan and credit balance are up to date.
        </p>
      )}

      <Button
        className="mt-6 w-full bg-blue-600 text-white hover:bg-blue-500 sm:w-auto"
        disabled={
          isCreating ||
          status === 'loading' ||
          status === 'checkout' ||
          status === 'awaiting'
        }
        onClick={() => void startCheckout()}
      >
        {isCreating ? (
          <><LoaderCircle className="size-4 animate-spin" /> Creating checkout…</>
        ) : planId === 'free' ? (
          'Use Free plan'
        ) : (
          `Continue with ${plans.find((plan) => plan.id === planId)?.name}`
        )}
      </Button>
    </div>
  )

  if (!embedded) {
    return <main className="min-h-dvh bg-[#07090d] text-zinc-100">{content}</main>
  }

  return (
    <div className="fixed inset-0 z-[80] overflow-y-auto bg-black/60 backdrop-blur-sm" role="dialog" aria-modal="true">
      {content}
    </div>
  )
}
