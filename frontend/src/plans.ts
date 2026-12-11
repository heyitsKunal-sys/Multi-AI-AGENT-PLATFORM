export type PlanId = 'free' | 'pro' | 'business'

export type Plan = {
  id: PlanId
  name: string
  price: string
  description: string
  features: string[]
  cta: string
  featured?: boolean
}

export const plans: Plan[] = [
  {
    id: 'free',
    name: 'Free',
    price: '₹0',
    description: 'For exploring BenchWork.',
    features: ['1,000 credits to start', 'All five specialist agents', 'Saved conversations'],
    cta: 'Start for free',
  },
  {
    id: 'pro',
    name: 'Pro',
    price: '₹499',
    description: 'For focused individual work.',
    features: ['20,000 credits every month', 'Priority responses', 'Advanced exports'],
    cta: 'Upgrade to Pro',
    featured: true,
  },
  {
    id: 'business',
    name: 'Business',
    price: '₹1,999',
    description: 'For teams that move quickly.',
    features: ['100,000 credits every month', 'Shared team workspace', 'Priority support'],
    cta: 'Choose Business',
  },
]

export function isPlanId(value: unknown): value is PlanId {
  return plans.some((plan) => plan.id === value)
}
