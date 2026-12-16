import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import {
  ArrowRight,
  ArrowLeft,
  BadgeDollarSign,
  Bot,
  Check,
  ChevronRight,
  Code2,
  Coins,
  Copy,
  FileText,
  LoaderCircle,
  LogOut,
  Maximize2,
  Menu,
  MessageSquare,
  PanelLeft,
  Paperclip,
  Pin,
  Plus,
  Presentation,
  Search,
  Send,
  Sparkles,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  UserRound,
  X,
  Zap,
} from 'lucide-react'
import {
  createUserWithEmailAndPassword,
  onAuthStateChanged,
  signInWithEmailAndPassword,
  signOut,
} from 'firebase/auth'
import type { User } from 'firebase/auth'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { apiUrl } from './api'
import { auth } from './firebase'
import PaymentPage from './Payment'
import { isPlanId, plans } from './plans'
import type { PlanId } from './plans'

type Page = 'landing' | 'login' | 'signup' | 'workspace' | 'payment'
type AgentId = 'auto' | 'chat' | 'coding' | 'pdf' | 'ppt' | 'search'

type WorkspaceMessage = {
  id: string
  role: 'user' | 'assistant'
  content: string
  images?: string[]
  sources?: SearchResponse['results']
  files?: GeneratedFile[]
  pdfSources?: PdfSource[]
  presentation?: Blob
  presentationId?: string | null
}

type GeneratedFile = {
  name: string
  language: string
  content: string
}

type CodingResponse = {
  reply: string
  files: GeneratedFile[]
}

type SearchResponse = {
  answer: string | null
  images: string[]
  results: Array<{
    title: string
    url: string
    content: string
  }>
}

type PdfSource = { page_number: number; text: string }
type PdfAnswer = { answer: string; sources: PdfSource[] }
type IndexedPdf = { document_id: string; page_count: number }
type AttachedPdf = { id: string; name: string }

async function postPdf<T>(path: string, token: string, body: FormData | string): Promise<T> {
  const response = await fetch(apiUrl(path), {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      ...(typeof body === 'string' ? { 'Content-Type': 'application/json' } : {}),
    },
    body,
  })

  const data = await response.json().catch(() => null)
  if (!response.ok || data === null) {
    const detail = typeof data?.detail === 'string' ? data.detail : null
    throw new Error(detail ?? `PDF request failed (HTTP ${response.status}).`)
  }

  return data as T
}

const PPTX_MEDIA_TYPE =
  'application/vnd.openxmlformats-officedocument.presentationml.presentation'

async function generatePresentation(
  topic: string, slideCount: number, token: string, conversationId: string,
) {
  const params = new URLSearchParams({ conversation_id: conversationId })
  const response = await fetch(apiUrl(`/ppt/generate?${params}`), {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ topic, slide_count: slideCount }),
  })

  if (!response.ok) {
    const data = await response.json().catch(() => null)
    const detail = typeof data?.detail === 'string' ? data.detail : null
    throw new Error(detail ?? `Presentation request failed (HTTP ${response.status}).`)
  }

  if (response.headers.get('content-type')?.split(';')[0] !== PPTX_MEDIA_TYPE) {
    throw new Error('The server did not return a PowerPoint file.')
  }

  const presentation = await response.blob()
  if (presentation.size === 0) throw new Error('The PowerPoint file was empty.')

  return presentation
}

function downloadPresentation(presentation: Blob) {
  const url = URL.createObjectURL(presentation)
  const link = document.createElement('a')
  link.href = url
  link.download = 'benchwork-presentation.pptx'
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

type Specialist = Exclude<AgentId, 'auto'>

async function chooseSpecialist(message: string, hasPdf: boolean, token: string): Promise<Specialist> {
  const response = await fetch(apiUrl('/auto/route'), {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ message, has_pdf: hasPdf }),
  })
  const decision = await response.json().catch(() => null)

  if (!response.ok) {
    throw new Error(typeof decision?.detail === 'string'
      ? decision.detail
      : 'Auto Agent could not select a specialist.')
  }

  const agent: unknown = decision?.agent
  if (agent !== 'chat' && agent !== 'coding' && agent !== 'search' && agent !== 'pdf' && agent !== 'ppt') {
    throw new Error('Auto Agent returned an invalid routing decision.')
  }

  if (agent === 'pdf' && (decision.requires_pdf || !hasPdf)) {
    throw new Error('Attach a PDF with the paperclip, then send your question again.')
  }

  return agent
}

async function readJsonResponse<T>(response: Response): Promise<T> {
  try {
    return await response.json() as T
  } catch {
    throw new Error('The server returned an unexpected response. Try again.')
  }
}

function requestedSlideCount(message: string): number {
  const count = message.match(
    /\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s*[-–]?\s*slides?\b/i,
  )?.[1].toLowerCase()
  if (!count) return 5

  const words = ['zero', 'one', 'two', 'three', 'four', 'five', 'six',
    'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve']
  const slides = /^\d+$/.test(count) ? Number(count) : words.indexOf(count)
  if (slides < 2 || slides > 10) throw new Error('Choose between 2 and 10 slides.')
  return slides
}

type ConversationSummary = {
  id: string | null
  title: string
  updated_at: string
  pinned: boolean
}

const workspaceAgents = [
  { id: 'auto' as AgentId, label: 'Auto Agent', icon: Sparkles },
  { id: 'chat' as AgentId, label: 'Chat', icon: MessageSquare },
  { id: 'coding' as AgentId, label: 'Coding', icon: Code2 },
  { id: 'pdf' as AgentId, label: 'PDF', icon: FileText },
  { id: 'ppt' as AgentId, label: 'PPT', icon: Presentation },
  { id: 'search' as AgentId, label: 'Search', icon: Search },
]

const workspaceEmptyStates: Record<
  AgentId,
  { title: string; description: string }
> = {
  auto: {
    title: 'How can I help?',
    description: 'Describe any task and Auto Agent will choose the right specialist.',
  },
  chat: {
    title: 'What are you thinking about?',
    description: 'Ask questions, explore ideas, and continue any conversation.',
  },
  coding: {
    title: 'What should we build?',
    description: 'Write, review, debug, or explain code and generate project files.',
  },
  search: {
    title: 'What should we research?',
    description: 'Search the web and get concise answers with source links and images.',
  },
  pdf: {
    title: 'What should we do with your PDF?',
    description: 'Analyze, summarize, extract, and create document-ready content.',
  },
  ppt: {
    title: 'What presentation should we create?',
    description: 'Turn an outline or idea into a structured, presentation-ready draft.',
  },
}


const navItems = [
  { label: 'How it works', href: '#how-it-works' },
  { label: 'Agents', href: '#agents' },
  { label: 'Pricing', href: '#pricing' },
]

const steps = [
  {
    number: '01',
    title: 'Choose an agent',
    description: 'Pick a specialist or let Auto Agent route your request.',
    icon: Sparkles,
  },
  {
    number: '02',
    title: 'Describe your task',
    description: 'Give your agent the context it needs in plain language.',
    icon: MessageSquare,
  },
  {
    number: '03',
    title: 'Review the output',
    description: 'Refine the result, continue the conversation, or export it.',
    icon: Check,
  },
]

const agents = [
  {
    id: 'chat' as AgentId,
    name: 'Chat',
    description: 'Think, brainstorm, and continue any conversation.',
    icon: MessageSquare,
  },
  {
    id: 'coding' as AgentId,
    name: 'Coding',
    description: 'Write, review, debug, and explain production-ready code.',
    icon: Code2,
  },
  {
    id: 'search' as AgentId,
    name: 'Search',
    description: 'Research the web and turn useful findings into answers.',
    icon: Search,
  },
  {
    id: 'ppt' as AgentId,
    name: 'PPT',
    description: 'Transform briefs and ideas into structured presentations.',
    icon: Presentation,
  },
  {
    id: 'pdf' as AgentId,
    name: 'PDF',
    description: 'Analyze documents and create polished PDF-ready content.',
    icon: FileText,
  },
]

const pageWidth = 'mx-auto w-full max-w-6xl px-5 sm:px-8 lg:px-10'

function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2 font-semibold tracking-tight">
      <span className="grid size-8 place-items-center rounded-lg border border-blue-400/30 bg-blue-500/15 text-blue-300 shadow-[0_0_24px_rgba(59,130,246,.18)]">
        <Sparkles className="size-4" />
      </span>
      {!compact && <span>BenchWork</span>}
    </span>
  )
}

function AgentScene() {
  return (
    <div className="agent-scene" aria-label="Animated AI agent network" role="img">
      <div className="agent-orbit agent-orbit-one" />
      <div className="agent-orbit agent-orbit-two" />
      <div className="agent-core">
        <span className="agent-core-glow" />
        <Sparkles className="size-9 text-white" />
      </div>
      {agents.map((agent, index) => {
        const Icon = agent.icon
        return (
          <div
            className={`agent-node agent-node-${index + 1}`}
            key={agent.id}
            title={agent.name}
          >
            <Icon className="size-5" />
            <span>{agent.name}</span>
          </div>
        )
      })}
      <div className="agent-particle agent-particle-one" />
      <div className="agent-particle agent-particle-two" />
      <div className="agent-particle agent-particle-three" />
    </div>
  )
}

function AuthPage({
  mode,
  onNavigate,
}: {
  mode: 'login' | 'signup'
  onNavigate: (page: Page) => void
}) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [isBusy, setIsBusy] = useState(false)
  const isSignup = mode === 'signup'

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (isBusy) return

    setError('')
    setIsBusy(true)

    try {
      if (isSignup) {
        await createUserWithEmailAndPassword(auth, email.trim(), password)
      } else {
        await signInWithEmailAndPassword(auth, email.trim(), password)
      }
    } catch {
      setError(
        isSignup
          ? 'We could not create your account. Check your details and try again.'
          : 'We could not sign you in. Check your email and password.',
      )
    } finally {
      setIsBusy(false)
    }
  }

  return (
    <main className="relative grid min-h-dvh overflow-hidden bg-[#07090d] text-zinc-100 lg:grid-cols-[1fr_1fr]">
      <div className="absolute inset-0 bg-[radial-gradient(circle_at_20%_20%,rgba(37,99,235,.16),transparent_38%),radial-gradient(circle_at_85%_80%,rgba(14,165,233,.10),transparent_30%)]" />
      <section className="relative hidden min-h-dvh flex-col justify-between border-r border-white/8 p-12 lg:flex">
        <button
          type="button"
          className="w-fit"
          onClick={() => onNavigate('landing')}
          aria-label="Back to BenchWork"
        >
          <Logo />
        </button>
        <div className="max-w-lg">
          <span className="inline-flex items-center gap-2 rounded-full border border-blue-400/20 bg-blue-500/10 px-3 py-1 text-xs font-medium text-blue-200">
            <Zap className="size-3.5" /> One workspace. Five specialists.
          </span>
          <h1 className="mt-6 text-5xl leading-[1.08] font-semibold tracking-tight">
            Your ideas deserve a sharper workspace.
          </h1>
          <p className="mt-5 max-w-md text-lg leading-relaxed text-zinc-400">
            Chat, code, research, present, and work with documents without switching tools.
          </p>
        </div>
        <p className="text-sm text-zinc-600">Built for focused work.</p>
      </section>

      <section className="relative flex min-h-dvh items-center justify-center px-5 py-12 sm:px-8">
        <div className="w-full max-w-md">
          <div className="mb-10 flex items-center justify-between lg:hidden">
            <button
              type="button"
              onClick={() => onNavigate('landing')}
              aria-label="Back to BenchWork"
            >
              <Logo />
            </button>
            <Button
              className="text-zinc-300 hover:bg-white/10 hover:text-white"
              variant="ghost"
              size="sm"
              onClick={() => onNavigate('landing')}
            >
              <ArrowLeft className="size-4" /> Back to home
            </Button>
          </div>
          <Button
            className="mb-8 hidden text-zinc-400 hover:bg-white/10 hover:text-zinc-100 lg:inline-flex"
            variant="ghost"
            size="sm"
            onClick={() => onNavigate('landing')}
          >
            <ArrowLeft className="size-4" /> Back to home
          </Button>
          <div className="mb-8">
            <p className="text-sm font-medium text-blue-300">
              {isSignup ? 'Start your workspace' : 'Welcome back'}
            </p>
            <h2 className="mt-2 text-3xl font-semibold tracking-tight sm:text-4xl">
              {isSignup ? 'Create your account' : 'Sign in to BenchWork'}
            </h2>
            <p className="mt-3 text-sm leading-relaxed text-zinc-400">
              {isSignup
                ? 'Use your email to create a secure BenchWork account.'
                : 'Continue where you left off across every agent.'}
            </p>
          </div>

          <Card className="border-white/10 bg-white/[0.035] shadow-2xl shadow-black/30">
            <CardContent className="pt-6">
              <form className="space-y-5" onSubmit={handleSubmit}>
                <div className="space-y-2">
                  <label className="text-sm font-medium text-zinc-300" htmlFor="email">
                    Email address
                  </label>
                  <Input
                    id="email"
                    className="h-11 bg-black/20 text-zinc-100"
                    type="email"
                    autoComplete="email"
                    placeholder="you@example.com"
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                    required
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-sm font-medium text-zinc-300" htmlFor="password">
                    Password
                  </label>
                  <Input
                    id="password"
                    className="h-11 bg-black/20 text-zinc-100"
                    type="password"
                    autoComplete={isSignup ? 'new-password' : 'current-password'}
                    placeholder="At least 6 characters"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    minLength={6}
                    required
                  />
                </div>
                {error && (
                  <p className="rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-200" role="alert">
                    {error}
                  </p>
                )}
                <Button
                  className="h-11 w-full bg-blue-600 text-white hover:bg-blue-500"
                  type="submit"
                  disabled={isBusy}
                >
                  {isBusy ? 'Please wait…' : isSignup ? 'Create account' : 'Sign in'}
                  {!isBusy && <ArrowRight className="size-4" />}
                </Button>
              </form>
              <div className="mt-6 text-center text-sm text-zinc-400">
                {isSignup ? 'Already have an account?' : 'New to BenchWork?'}{' '}
                <button
                  type="button"
                  className="font-medium text-blue-300 hover:text-blue-200"
                  onClick={() => onNavigate(isSignup ? 'login' : 'signup')}
                >
                  {isSignup ? 'Sign in' : 'Create an account'}
                </button>
              </div>
            </CardContent>
          </Card>
        </div>
      </section>
    </main>
  )
}

function LandingPage({
  onNavigate,
  onSelectPlan,
}: {
  onNavigate: (page: Page) => void
  onSelectPlan: (planId: PlanId) => void
}) {
  const [menuOpen, setMenuOpen] = useState(false)

  return (
    <div className="min-h-dvh bg-[#07090d] text-zinc-100">
      <header className="sticky top-0 z-50 border-b border-white/8 bg-[#07090d]/85 backdrop-blur-xl">
        <div className={`${pageWidth} flex h-16 items-center justify-between`}>
          <a href="#top" aria-label="BenchWork home">
            <Logo />
          </a>
          <nav className="hidden items-center gap-8 text-sm text-zinc-400 md:flex" aria-label="Main navigation">
            {navItems.map((item) => (
              <a className="transition hover:text-white" href={item.href} key={item.href}>
                {item.label}
              </a>
            ))}
          </nav>
          <div className="hidden items-center gap-2 md:flex">
            <Button variant="ghost" onClick={() => onNavigate('login')}>
              Log in
            </Button>
            <Button className="bg-blue-600 text-white hover:bg-blue-500" onClick={() => onNavigate('signup')}>
              Get started
            </Button>
          </div>
          <Button
            className="md:hidden"
            variant="ghost"
            size="icon"
            onClick={() => setMenuOpen((open) => !open)}
            aria-label={menuOpen ? 'Close menu' : 'Open menu'}
          >
            {menuOpen ? <X /> : <Menu />}
          </Button>
        </div>
        {menuOpen && (
          <nav className="border-t border-white/8 px-5 py-4 md:hidden" aria-label="Mobile navigation">
            <div className="flex flex-col gap-1">
              {navItems.map((item) => (
                <a
                  className="rounded-lg px-3 py-3 text-sm text-zinc-300 hover:bg-white/5"
                  href={item.href}
                  key={item.href}
                  onClick={() => setMenuOpen(false)}
                >
                  {item.label}
                </a>
              ))}
              <div className="mt-3 grid grid-cols-2 gap-2">
                <Button variant="outline" onClick={() => onNavigate('login')}>Log in</Button>
                <Button className="bg-blue-600 text-white" onClick={() => onNavigate('signup')}>
                  Get started
                </Button>
              </div>
            </div>
          </nav>
        )}
      </header>

      <main id="top">
        <section className={`${pageWidth} grid min-h-[calc(100dvh-4rem)] items-center gap-10 py-16 lg:grid-cols-[.9fr_1.1fr] lg:py-20`}>
          <div className="relative z-10">
            <div className="inline-flex items-center gap-2 rounded-full border border-blue-400/20 bg-blue-500/10 px-3 py-1 text-xs font-medium text-blue-200">
              <span className="size-1.5 rounded-full bg-blue-400 shadow-[0_0_12px_#60a5fa]" />
              Five focused agents. One place.
            </div>
            <h1 className="mt-6 max-w-2xl text-5xl leading-[1.02] font-semibold tracking-[-0.04em] sm:text-6xl lg:text-7xl">
              One workspace.
              <span className="block text-zinc-500">Five AI agents.</span>
            </h1>
            <p className="mt-6 max-w-xl text-base leading-relaxed text-zinc-400 sm:text-lg">
              Chat, write code, research the web, build presentations, and work with documents—without switching tools.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Button className="h-11 bg-blue-600 px-5 text-white hover:bg-blue-500" onClick={() => onNavigate('signup')}>
                Start for free <ArrowRight className="size-4" />
              </Button>
              <Button
                className="h-11 px-5 text-zinc-950"
                variant="outline"
                onClick={() =>
                  document
                    .querySelector('#how-it-works')
                    ?.scrollIntoView({ behavior: 'smooth' })
                }
              >
                See how it works
              </Button>
            </div>
            <div className="mt-8 flex flex-wrap gap-x-6 gap-y-2 text-xs text-zinc-500">
              {['No credit card', 'Save conversations', 'Five specialists'].map((item) => (
                <span className="inline-flex items-center gap-1.5" key={item}>
                  <Check className="size-3.5 text-blue-400" /> {item}
                </span>
              ))}
            </div>
          </div>
          <AgentScene />
        </section>

        <section id="how-it-works" className="border-y border-white/8 bg-white/[0.012]">
          <div className={`${pageWidth} py-20 sm:py-24`}>
            <div className="mx-auto max-w-xl text-center">
              <p className="text-sm font-medium text-blue-300">Simple by design</p>
              <h2 className="mt-3 text-3xl font-semibold tracking-tight sm:text-4xl">From prompt to progress</h2>
              <p className="mt-4 text-zinc-400">Three steps. No complicated setup.</p>
            </div>
            <div className="mt-10 grid gap-4 md:grid-cols-3">
              {steps.map((step) => {
                const Icon = step.icon
                return (
                  <Card className="border-white/8 bg-[#0d1016] transition hover:-translate-y-1 hover:border-blue-400/25" key={step.number}>
                    <CardHeader>
                      <div className="flex items-center justify-between">
                        <span className="grid size-9 place-items-center rounded-lg border border-white/8 bg-white/[0.03] text-zinc-300">
                          <Icon className="size-4" />
                        </span>
                        <span className="font-mono text-xs text-zinc-400">{step.number}</span>
                      </div>
                      <CardTitle className="pt-4 text-lg text-blue-800">{step.title}</CardTitle>
                      <CardDescription className="leading-relaxed text-zinc-100">
                        {step.description}
                      </CardDescription>
                    </CardHeader>
                  </Card>
                )
              })}
            </div>
          </div>
        </section>

        <section id="agents" className={`${pageWidth} py-20 sm:py-24`}>
          <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <p className="text-sm font-medium text-blue-300">Built for real tasks</p>
              <h2 className="mt-3 text-3xl font-semibold tracking-tight sm:text-4xl">A specialist for every job</h2>
            </div>
            <p className="max-w-md text-sm leading-relaxed text-zinc-400">
              Start with the right agent and keep every project in one calm, connected workspace.
            </p>
          </div>

          <Card className="mt-10 border-blue-400/20 bg-gradient-to-br from-blue-950/50 to-[#0d1016]">
            <CardHeader className="sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-center gap-4">
                <span className="grid size-11 place-items-center rounded-xl bg-blue-600 text-white shadow-lg shadow-blue-950">
                  <Bot className="size-5" />
                </span>
                <div>
                  <CardTitle className="text-lg text-zinc-100">Auto Agent</CardTitle>
                  <CardDescription className="mt-1 text-zinc-400">
                    Describe the task. Auto routes it to the right specialist.
                  </CardDescription>
                </div>
              </div>
              <span className="mt-4 inline-flex w-fit items-center gap-1 rounded-full border border-blue-400/20 bg-blue-500/10 px-3 py-1 text-xs text-blue-200 sm:mt-0">
                Smart routing <ChevronRight className="size-3" />
              </span>
            </CardHeader>
          </Card>

          <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {agents.map((agent) => {
              const Icon = agent.icon
              return (
                <Card className="border-white/8 bg-[#0d1016] transition hover:border-white/16" key={agent.id}>
                  <CardHeader>
                    <span className="grid size-10 place-items-center rounded-lg border border-white/8 bg-white/[0.03] text-zinc-300">
                      <Icon className="size-4" />
                    </span>
                    <CardTitle className="pt-3 text-base text-white">{agent.name}</CardTitle>
                    <CardDescription className="leading-relaxed text-zinc-400">
                      {agent.description}
                    </CardDescription>
                  </CardHeader>
                </Card>
              )
            })}
          </div>
        </section>

        <section id="pricing" className="border-y border-white/8 bg-white/[0.012]">
          <div className={`${pageWidth} py-20 sm:py-24`}>
            <div className="mx-auto max-w-xl text-center">
              <p className="text-sm font-medium text-blue-300">Simple pricing</p>
              <h2 className="mt-3 text-3xl font-semibold tracking-tight sm:text-4xl">Start small. Scale when ready.</h2>
            </div>
            <div className="mt-10 grid gap-4 lg:grid-cols-3">
              {plans.map((plan) => (
                <Card
                  className={`bg-[#0d1016] ${plan.featured ? 'border-blue-500/60 shadow-xl shadow-blue-950/30' : 'border-white/8'}`}
                  key={plan.name}
                >
                  <CardHeader>
                    <div className="flex items-center justify-between">
                      <CardTitle className="text-white">{plan.name}</CardTitle>
                      {plan.featured && (
                        <span className="rounded-full bg-blue-500/15 px-2 py-1 text-[10px] font-medium text-blue-300">
                          MOST POPULAR
                        </span>
                      )}
                    </div>
                    <CardDescription className="text-zinc-400">{plan.description}</CardDescription>
                    <p className="pt-5 text-4xl font-semibold tracking-tight text-white">{plan.price}<span className="text-sm font-normal text-zinc-500"> / month</span></p>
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
                      className={`mt-7 w-full ${plan.featured ? 'bg-blue-600 text-white hover:bg-blue-500' : ''}`}
                      variant={plan.featured ? 'default' : 'outline'}
                      onClick={() => onSelectPlan(plan.id)}
                    >
                      {plan.cta}
                    </Button>
                  </CardContent>
                </Card>
              ))}
            </div>
          </div>
        </section>

        <section className={`${pageWidth} py-20`}>
          <div className="overflow-hidden rounded-3xl border border-blue-400/20 bg-[radial-gradient(circle_at_top_left,rgba(37,99,235,.23),transparent_45%),#0d1016] px-6 py-14 text-center sm:px-12">
            <Sparkles className="mx-auto size-7 text-blue-300" />
            <h2 className="mx-auto mt-5 max-w-xl text-3xl font-semibold tracking-tight sm:text-4xl">
              Give every idea a better place to start.
            </h2>
            <p className="mx-auto mt-4 max-w-lg text-zinc-400">
              Create your account and move from question to finished work in one workspace.
            </p>
            <Button className="mt-7 bg-blue-600 px-6 text-white hover:bg-blue-500" onClick={() => onNavigate('signup')}>
              Create free account <ArrowRight className="size-4" />
            </Button>
          </div>
        </section>
      </main>

      <footer className="border-t border-white/8">
        <div className={`${pageWidth} flex flex-col gap-5 py-8 sm:flex-row sm:items-center sm:justify-between`}>
          <Logo />
          <p className="text-xs text-zinc-600">© 2026 BenchWork. Built for better work.</p>
          <div className="flex gap-5 text-xs text-zinc-500">
            {navItems.map((item) => (
              <a className="hover:text-zinc-300" href={item.href} key={item.href}>{item.label}</a>
            ))}
          </div>
        </div>
      </footer>
    </div>
  )
}

function buildPreview(files: GeneratedFile[]): string | null {
  const entry = files.find((file) => file.name.toLowerCase() === 'index.html')
    ?? files.find((file) => file.language === 'html')
  if (!entry) return null

  const document = new DOMParser().parseFromString(entry.content, 'text/html')
  document.querySelectorAll('base, meta[http-equiv]').forEach((node) => node.remove())

  const policy = document.createElement('meta')
  policy.httpEquiv = 'Content-Security-Policy'
  policy.content = "default-src 'none'; script-src 'unsafe-inline' data:; style-src 'unsafe-inline' data:; img-src data:; font-src data:; base-uri 'none'; form-action 'none'"
  document.head.prepend(policy)

  for (const element of Array.from(document.querySelectorAll('script[src], link[rel="stylesheet"][href]'))) {
    const isScript = element.tagName === 'SCRIPT'
    const attribute = isScript ? 'src' : 'href'
    const filename = element.getAttribute(attribute)?.replace(/^\.\//, '')
    const file = files.find((item) =>
      item.name === filename && item.language === (isScript ? 'javascript' : 'css'),
    )
    if (file) {
      const mime = isScript ? 'text/javascript' : 'text/css'
      element.setAttribute(attribute, `data:${mime};charset=utf-8,${encodeURIComponent(file.content)}`)
    }
  }

  return '<!doctype html>' + document.documentElement.outerHTML
}

const tokenRefreshes = new WeakMap<User, Promise<string>>()

async function fetchChatHistory(
  user: User,
  path: string,
  signal: AbortSignal,
): Promise<Response> {
  function assertActiveSession() {
    signal.throwIfAborted()
    if (auth.currentUser !== user) {
      throw new Error('Your sign-in session changed. Please try again.')
    }
  }

  function request(token: string) {
    assertActiveSession()
    return fetch(apiUrl(path), {
      headers: { Authorization: `Bearer ${token}` },
      signal,
    })
  }

  assertActiveSession()
  const originalToken = await user.getIdToken()
  const response = await request(originalToken)
  if (response.status !== 401) return response

  assertActiveSession()
  const currentToken = await user.getIdToken()
  assertActiveSession()

  if (currentToken !== originalToken) return request(currentToken)

  let pendingRefresh = tokenRefreshes.get(user)
  if (!pendingRefresh) {
    pendingRefresh = user.getIdToken(true).finally(() => {
      tokenRefreshes.delete(user)
    })
    tokenRefreshes.set(user, pendingRefresh)
  }

  return request(await pendingRefresh)
}

function Workspace({
  user,
  onLogout,
  onOpenPricing,
  paymentOpen,
  selectedPlan,
  onClosePayment,
}: {
  user: User
  onLogout: () => void
  onOpenPricing: () => void
  paymentOpen: boolean
  selectedPlan: PlanId
  onClosePayment: () => void
}) {
  const [selectedAgent, setSelectedAgent] = useState<AgentId>('auto')
  const [draft, setDraft] = useState('')
  const [slideCount, setSlideCount] = useState(5)
  const [pendingPdf, setPendingPdf] = useState<File | null>(null)
  const [pdfByConversation, setPdfByConversation] = useState<Record<string, AttachedPdf>>({})
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [panelMode, setPanelMode] = useState<'code' | 'preview'>('code')
  const [panelExpanded, setPanelExpanded] = useState(false)
  const [historyLoading, setHistoryLoading] = useState(true)
  const [activeFile, setActiveFile] = useState('')
  const [messages, setMessages] = useState<WorkspaceMessage[]>([])
  const [codingFiles, setCodingFiles] = useState<GeneratedFile[]>([])
  const [isSending, setIsSending] = useState(false)
  const [error, setError] = useState('')
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [conversationStatus, setConversationStatus] = useState<
    'loading' | 'ready' | 'error'
  >('loading')
  const [conversationListAttempt, setConversationListAttempt] = useState(0)
  const [billingAccount, setBillingAccount] = useState<{
    plan_id: PlanId
    credits: number
  } | null>(null)
  const [conversationId, setConversationId] = useState<string | null>(() =>
    crypto.randomUUID(),
  )
  const pdfConversationKey = conversationId ?? 'earlier'
  const attachedPdf = pdfByConversation[pdfConversationKey]
  const codingActive = selectedAgent === 'coding'
  const selectedFile = codingFiles.find((file) => file.name === activeFile)
  const previewDocument = previewOpen && panelMode === 'preview' ? buildPreview(codingFiles) : null

  useEffect(() => {
    const controller = new AbortController()

    async function loadBilling() {
      try {
        const token = await user.getIdToken()
        const response = await fetch(apiUrl('/billing/status'), {
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
        })
        if (!response.ok) return
        const account = await readJsonResponse<{
          plan_id: PlanId
          credits: number
        }>(response)
        if (!controller.signal.aborted) setBillingAccount(account)
      } catch (requestError) {
        if (!controller.signal.aborted && requestError instanceof Error) {
          setError(requestError.message)
        }
      }
    }

    void loadBilling()
    return () => controller.abort()
  }, [user])

  useEffect(() => {
    const controller = new AbortController()

    async function loadConversations() {
      try {
        const response = await fetchChatHistory(user, '/chat/conversations', controller.signal)
        if (!response.ok) {
          throw new Error(response.status === 401
            ? 'Could not verify your session. Try loading chats again.'
            : 'Could not load recent chats.')
        }

        const data = await readJsonResponse<ConversationSummary[]>(response)
        if (!controller.signal.aborted) {
          setConversations(data)
          setConversationStatus('ready')
        }
      } catch (requestError) {
        if (!controller.signal.aborted) {
          setConversationStatus('error')
          setError(
            requestError instanceof Error
              ? requestError.message
              : 'Could not load recent chats.',
          )
        }
      }
    }

    void loadConversations()
    return () => controller.abort()
  }, [user, conversationListAttempt])

  useEffect(() => {
    const controller = new AbortController()

    async function loadConversation() {
      try {
        const path = conversationId
          ? `/chat?${new URLSearchParams({ conversation_id: conversationId })}`
          : '/chat'
        const response = await fetchChatHistory(user, path, controller.signal)
        if (!response.ok) throw new Error('Could not load this chat.')

        const turns = await readJsonResponse<Array<{
          id: string
          message: string
          reply: string
          agent: AgentId
          files?: GeneratedFile[]
          images?: string[]
          sources?: SearchResponse['results']
          pdf_sources?: PdfSource[]
          pdf_document?: AttachedPdf | null
          presentation_id?: string | null
        }>>(response)
        if (!controller.signal.aborted) {
          const latest = turns.at(-1)
          if (latest) setSelectedAgent(latest.agent)
          const newestFirst = [...turns].reverse()
          const document = newestFirst.find((turn) => turn.pdf_document)?.pdf_document
          if (document) {
            const key = conversationId ?? 'earlier'
            setPdfByConversation((current) => ({ ...current, [key]: document }))
          }
          const files = newestFirst.find((turn) => turn.files?.length)?.files ?? []
          setCodingFiles(files)
          setActiveFile(files[0]?.name ?? '')
          setMessages(
            turns.flatMap((turn) => [
              {
                id: `${turn.id}-user`,
                role: 'user' as const,
                content: turn.message,
              },
              {
                id: `${turn.id}-assistant`,
                role: 'assistant' as const,
                content: turn.reply,
                images: turn.images,
                sources: turn.sources,
                files: turn.files,
                pdfSources: turn.pdf_sources,
                presentationId: turn.presentation_id,
              },
            ]),
          )
        }
      } catch (requestError) {
        if (!controller.signal.aborted) {
          setError(
            requestError instanceof Error
              ? requestError.message
              : 'Could not load this chat.',
          )
        }
      } finally {
        if (!controller.signal.aborted) setHistoryLoading(false)
      }
    }

    void loadConversation()
    return () => controller.abort()
  }, [conversationId, user])

  function resetConversation() {
    setMessages([])
    setPendingPdf(null)
    setCodingFiles([])
    setActiveFile('')
    setPreviewOpen(false)
    setPanelMode('code')
    setPanelExpanded(false)
    setDraft('')
    setError('')
  }

  function startNewChat() {
    setHistoryLoading(true)
    setConversationId(crypto.randomUUID())
    resetConversation()
  }

  async function toggleConversationPin(conversation: ConversationSummary) {
    try {
      const currentUser = auth.currentUser
      if (!currentUser) throw new Error('Please sign in again.')

      const token = await currentUser.getIdToken()
      const id = conversation.id ?? 'earlier'
      const response = await fetch(apiUrl(`/chat/conversations/${id}/pin`), {
        method: 'PATCH',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!response.ok) throw new Error('Could not pin this chat.')

      const data = await readJsonResponse<{ pinned: boolean }>(response)
      setConversations((current) =>
        current
          .map((item) =>
            item.id === conversation.id
              ? { ...item, pinned: data.pinned }
              : item,
          )
          .sort((left, right) => {
            if (left.pinned !== right.pinned) return left.pinned ? -1 : 1
            return (
              new Date(right.updated_at).getTime() -
              new Date(left.updated_at).getTime()
            )
          }),
      )
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Could not pin this chat.',
      )
    }
  }

  async function deleteConversation(conversation: ConversationSummary) {
    try {
      const currentUser = auth.currentUser
      if (!currentUser) throw new Error('Please sign in again.')

      const token = await currentUser.getIdToken()
      const id = conversation.id ?? 'earlier'
      const response = await fetch(apiUrl(`/chat/conversations/${id}`), {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${token}` },
      })
      if (!response.ok) throw new Error('Could not delete this chat.')

      setConversations((current) =>
        current.filter((item) => item.id !== conversation.id),
      )
      if (conversation.id === conversationId) startNewChat()
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Could not delete this chat.',
      )
    }
  }

  function recordSavedConversation(targetId: string | null, text: string) {
    if (targetId !== conversationId) {
      setHistoryLoading(true)
      setConversationId(targetId)
    }
    setConversations((current) => {
      const existing = current.find((conversation) => conversation.id === targetId)
      const updated = {
        id: targetId,
        title: existing?.title ?? (targetId ? text.replace(/\s+/g, ' ').slice(0, 60) : 'Earlier chat'),
        updated_at: new Date().toISOString(),
        pinned: existing?.pinned ?? false,
      }
      return [updated, ...current.filter((conversation) => conversation.id !== targetId)]
        .sort((a, b) => Number(b.pinned) - Number(a.pinned))
    })
  }

  async function downloadSavedPresentation(message: WorkspaceMessage) {
    if (message.presentation) {
      downloadPresentation(message.presentation)
      return
    }

    if (!message.presentationId) return

    setError('')
    try {
      const response = await fetchChatHistory(
        user,
        `/ppt/download/${encodeURIComponent(message.presentationId)}`,
        new AbortController().signal,
      )
      if (!response.ok) throw new Error('Could not download the saved presentation.')
      downloadPresentation(await response.blob())
    } catch (error) {
      setError(error instanceof Error ? error.message : 'Could not download the presentation.')
    }
  }

  async function sendMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const text = draft.trim()
    if (!text || isSending || historyLoading) return

    if (selectedAgent === 'pdf' && !pendingPdf && !attachedPdf) {
      setError('Attach a PDF before asking a question.')
      return
    }

    const userMessage: WorkspaceMessage = {
      id: crypto.randomUUID(),
      role: 'user',
      content: text,
    }

    setMessages((current) => [...current, userMessage])
    setDraft('')
    setError('')
    setIsSending(true)

    try {
      const currentUser = auth.currentUser
      if (!currentUser) throw new Error('Please sign in again.')

      const token = await currentUser.getIdToken()
      const agent = selectedAgent === 'auto'
        ? await chooseSpecialist(text, Boolean(pendingPdf || attachedPdf), token)
        : selectedAgent

      if (auth.currentUser !== currentUser) throw new Error('Your sign-in session changed.')

      if (agent === 'ppt') {
        const targetId = conversationId ?? crypto.randomUUID()
        const count = selectedAgent === 'auto' ? requestedSlideCount(text) : slideCount
        const presentation = await generatePresentation(text, count, token, targetId)
        setMessages((current) => [
          ...current,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: `Your ${count}-slide presentation is ready.`,
            presentation,
          },
        ])
        recordSavedConversation(targetId, text)
        return
      }

      if (agent === 'pdf') {
        const targetId = conversationId ?? crypto.randomUUID()
        let document = attachedPdf
        if (pendingPdf) {
          const form = new FormData()
          form.append('file', pendingPdf)
          const indexed = await postPdf<IndexedPdf>('/documents/index', token, form)
          document = { id: indexed.document_id, name: pendingPdf.name }
          const savedPdf = document
          setPdfByConversation((current) => ({
            ...current,
            [pdfConversationKey]: savedPdf,
          }))
          setPendingPdf(null)
        }

        if (!document) throw new Error('Attach a PDF before asking a question.')

        const params = new URLSearchParams({ conversation_id: targetId })
        const result = await postPdf<PdfAnswer>(
          `/documents/${encodeURIComponent(document.id)}/ask?${params}`,
          token,
          JSON.stringify({ question: text }),
        )
        setMessages((current) => [
          ...current,
          {
            id: crypto.randomUUID(),
            role: 'assistant',
            content: result.answer,
            pdfSources: result.sources,
          },
        ])
        recordSavedConversation(targetId, text)
        return
      }

      const route = agent === 'coding' ? '/coding'
        : agent === 'search' ? '/search' : '/chat'
      const targetId = conversationId ?? (route === '/chat' ? null : crypto.randomUUID())
      const endpoint = targetId
        ? `${route}?${new URLSearchParams({ conversation_id: targetId })}`
        : route
      const body =
        agent === 'search'
          ? { query: text, include_images: true }
          : { message: text }
      const response = await fetch(apiUrl(endpoint), {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${token}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
      })

      if (!response.ok) {
        const responseBody = await response.json().catch(() => null)
        const detail =
          typeof responseBody?.detail === 'string'
            ? responseBody.detail
            : `The ${agent} agent is unavailable.`
        throw new Error(detail)
      }

      let reply = ''
      let responseImages: string[] = []
      let responseFiles: GeneratedFile[] = []
      let responseSources: SearchResponse['results'] = []
      if (agent === 'coding') {
        const data = await readJsonResponse<CodingResponse>(response)
        reply = data.reply
        responseFiles = data.files
        if (responseFiles.length > 0) {
          setCodingFiles(responseFiles)
          setActiveFile(responseFiles[0].name)
          setPanelMode('code')
          setPreviewOpen(true)
        }
      } else if (agent === 'search') {
        const data = await readJsonResponse<SearchResponse>(response)
        responseImages = data.images
        responseSources = data.results
        reply = data.answer || 'Here are the most relevant results.'
      } else {
        const data = await readJsonResponse<{ reply: string }>(response)
        reply = data.reply
      }

      setMessages((current) => [
        ...current,
        {
          id: crypto.randomUUID(),
          role: 'assistant',
          content: reply,
          images: responseImages,
          sources: responseSources,
          files: responseFiles,
        },
      ])
      recordSavedConversation(targetId, text)
    } catch (requestError) {
      setMessages((current) =>
        current.filter((message) => message.id !== userMessage.id),
      )
      setDraft(text)
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Could not contact the agent.',
      )
    } finally {
      setIsSending(false)
    }
  }

  return (
    <div className="flex h-dvh overflow-hidden bg-[#080a0f] text-zinc-100">
      {sidebarOpen && (
        <button
          type="button"
          className="fixed inset-0 z-40 bg-black/70 lg:hidden"
          onClick={() => setSidebarOpen(false)}
          aria-label="Close sidebar"
        />
      )}

      <aside
        className={`fixed inset-y-0 left-0 z-50 flex h-dvh w-72 flex-col overflow-hidden border-r border-white/8 bg-[#0b0e14] transition-transform lg:static lg:h-full lg:translate-x-0 ${
          sidebarOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="flex h-16 items-center justify-between border-b border-white/8 px-5">
          <Logo />
          <Button
            className="lg:hidden"
            variant="ghost"
            size="icon"
            onClick={() => setSidebarOpen(false)}
            aria-label="Close sidebar"
          >
            <X className="size-4" />
          </Button>
        </div>
        <div className="shrink-0 p-4">
          <Button
            className="h-11 w-full bg-blue-600 text-white hover:bg-blue-500"
            onClick={startNewChat}
            disabled={isSending}
          >
            <Plus className="size-5" /> New chat
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-2 overscroll-contain [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
          <p className="px-2 pb-3 text-xs font-medium text-zinc-500">Recent chats</p>
          <nav className="space-y-1" aria-label="Recent chats">
            {conversationStatus === 'loading' && (
              <p className="px-2 py-3 text-sm text-zinc-500">Loading chats…</p>
            )}
            {conversationStatus === 'error' && (
              <div className="px-2 py-3 text-sm text-red-300">
                <p>Could not load chats.</p>
                <Button
                  className="mt-2"
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    setError('')
                    setConversationStatus('loading')
                    setConversationListAttempt((attempt) => attempt + 1)
                  }}
                >
                  Retry
                </Button>
              </div>
            )}
            {conversationStatus === 'ready' && conversations.length === 0 && (
              <p className="px-2 py-3 text-sm text-zinc-500">No saved chats yet.</p>
            )}
            {conversations.map((conversation) => (
              <div
                className={`group flex items-center rounded-lg transition ${
                  conversation.id === conversationId
                    ? 'bg-white/[0.055] text-zinc-100'
                    : 'text-zinc-400 hover:bg-white/[0.035] hover:text-zinc-200'
                }`}
                key={conversation.id ?? 'earlier'}
              >
                <button
                  type="button"
                  className="flex min-w-0 flex-1 items-center gap-3 px-3 py-3 text-left text-sm"
                  title={conversation.title}
                  disabled={isSending}
                  onClick={() => {
                    if (conversation.id !== conversationId) {
                      resetConversation()
                      setHistoryLoading(true)
                      setConversationId(conversation.id)
                    }
                    setSidebarOpen(false)
                  }}
                >
                  <MessageSquare className="size-4 shrink-0" />
                  <span className="truncate">{conversation.title}</span>
                </button>
                <div className="flex shrink-0 pr-1 opacity-0 transition-opacity group-hover:opacity-100 group-focus-within:opacity-100">
                  <Button
                    variant="ghost"
                    size="icon"
                    className={conversation.pinned ? 'text-blue-300' : ''}
                    onClick={() => void toggleConversationPin(conversation)}
                    aria-label={conversation.pinned ? 'Unpin chat' : 'Pin chat'}
                    title={conversation.pinned ? 'Unpin chat' : 'Pin chat'}
                  >
                    <Pin className={`size-3.5 ${conversation.pinned ? 'fill-current' : ''}`} />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon"
                    className="text-zinc-500 hover:bg-red-500/10 hover:text-red-300"
                    disabled={isSending}
                    onClick={() => void deleteConversation(conversation)}
                    aria-label="Delete chat"
                    title="Delete chat"
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              </div>
            ))}
          </nav>
        </div>
        <div className="shrink-0 border-t border-white/8 p-4">
          <div className="flex items-center gap-3 rounded-xl px-2 py-2">
            <span className="grid size-9 place-items-center rounded-full bg-zinc-800 text-zinc-300">
              <UserRound className="size-4" />
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{user.email}</p>
              <p className="mt-0.5 flex items-center gap-1 text-xs text-zinc-500">
                <Coins className="size-3" />
                {billingAccount
                  ? `${billingAccount.credits.toLocaleString()} credits`
                  : 'Loading credits…'}
              </p>
            </div>
            <Button
              variant="ghost"
              size="icon"
              onClick={onOpenPricing}
              aria-label="Plans and pricing"
              title="Plans and pricing"
            >
              <BadgeDollarSign className="size-4" />
            </Button>
            <Button variant="ghost" size="icon" onClick={onLogout} aria-label="Log out">
              <LogOut className="size-4" />
            </Button>
          </div>
        </div>
      </aside>

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-16 items-center justify-between border-b border-white/8 px-4 sm:px-6">
          <div className="flex items-center gap-3">
            <Button
              className="lg:hidden"
              variant="ghost"
              size="icon"
              onClick={() => setSidebarOpen(true)}
              aria-label="Open sidebar"
            >
              <PanelLeft className="size-5" />
            </Button>
            <div>
              <p className="text-sm font-medium">BenchWork Workspace</p>
              <p className="text-xs text-zinc-500">Your private AI workspace</p>
            </div>
          </div>
          {codingFiles.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              className="border-white/15 bg-[#0d1118] text-zinc-100 hover:border-white/25 hover:bg-[#1a1f29] hover:text-white"
              onClick={() => setPreviewOpen((open) => !open)}
            >
              <Code2 className="size-4" /> Preview
            </Button>
          )}
        </header>

        <div className="flex min-h-0 flex-1">
          <section className="flex min-w-0 flex-1 flex-col">
            <div className="flex min-h-0 flex-1 flex-col px-4 pb-5 sm:px-8">
              <div className="mx-auto flex min-h-0 w-full max-w-3xl flex-1 flex-col">
                {messages.length === 0 && (
                  <div className="flex min-h-0 flex-1 items-center justify-center text-center">
                    <div className="flex flex-col items-center">
                      <span className="grid size-12 place-items-center rounded-2xl border border-blue-400/20 bg-blue-500/10 text-blue-300">
                        {codingActive ? <Code2 className="size-6" /> : <Sparkles className="size-6" />}
                      </span>
                      <h1 className="mt-4 text-2xl font-semibold tracking-tight sm:text-3xl">
                        {workspaceEmptyStates[selectedAgent].title}
                      </h1>
                      <p className="mt-2 text-sm text-zinc-500">
                        {workspaceEmptyStates[selectedAgent].description}
                      </p>
                    </div>
                  </div>
                )}

                {messages.length > 0 && (
                  <div className="min-h-0 flex-1 space-y-4 overflow-y-auto py-6 pr-2" role="log">
                    {messages.map((message) => (
                      <div
                        className={`flex gap-3 ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}
                        key={message.id}
                      >
                        {message.role === 'assistant' && (
                          <span className="grid size-9 shrink-0 place-items-center rounded-full bg-blue-600 text-white">
                            {codingActive ? <Code2 className="size-4" /> : <Sparkles className="size-4" />}
                          </span>
                        )}
                        <div className={`max-w-[85%] ${message.role === 'user' ? 'order-first' : ''}`}>
                          <p
                            className={`whitespace-pre-wrap rounded-xl px-4 py-3 text-sm leading-relaxed ${
                              message.role === 'user'
                                ? 'rounded-tr-sm bg-blue-600 text-white'
                                : 'rounded-tl-sm bg-[#10151e] text-zinc-200'
                            }`}
                          >
                            {message.content}
                          </p>
                          {message.images && message.images.length > 0 && (
                            <div className="mt-3 grid grid-cols-2 gap-2">
                              {message.images.slice(0, 4).map((imageUrl) => (
                                <a
                                  className="group overflow-hidden rounded-lg border border-white/8 bg-black/20"
                                  href={imageUrl}
                                  key={imageUrl}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  <img
                                    className="aspect-video h-full w-full object-cover transition duration-300 group-hover:scale-[1.03]"
                                    src={imageUrl}
                                    alt="Search result"
                                    loading="lazy"
                                    referrerPolicy="no-referrer"
                                  />
                                </a>
                              ))}
                            </div>
                          )}
                          {!!message.sources?.length && (
                            <ul className="mt-2 space-y-1 text-sm text-blue-300">
                              {message.sources.map((source, index) => (
                                <li key={`${source.url}-${index}`}>
                                  <a href={source.url} target="_blank" rel="noreferrer" className="underline">
                                    {source.title}
                                  </a>
                                </li>
                              ))}
                            </ul>
                          )}
                          {(message.presentation || message.presentationId) && (
                            <Button
                              type="button"
                              className="mt-2 border-white/15 bg-[#0d1118] text-zinc-100 hover:bg-[#1a1f29]"
                              variant="outline"
                              onClick={() => void downloadSavedPresentation(message)}
                            >
                              <Presentation className="size-4" /> Download PowerPoint
                            </Button>
                          )}
                          {!!message.pdfSources?.length && (
                            <details className="mt-2 rounded-lg border border-white/10 px-3 py-2 text-sm text-zinc-300">
                              <summary className="cursor-pointer text-blue-300">View sources</summary>
                              <ol className="mt-3 space-y-3">
                                {message.pdfSources.map((source, index) => (
                                  <li key={`${source.page_number}-${index}`}>
                                    <strong>Page {source.page_number}</strong>
                                    <p className="mt-1 whitespace-pre-wrap break-words">{source.text}</p>
                                  </li>
                                ))}
                              </ol>
                            </details>
                          )}
                          {!!message.files?.length && (
                            <Button
                              className="mt-2 border-white/15 bg-[#0d1118] text-zinc-100 hover:border-white/25 hover:bg-[#1a1f29] hover:text-white"
                              variant="outline"
                              onClick={() => {
                                const files = message.files ?? []
                                setCodingFiles(files)
                                setActiveFile(files[0]?.name ?? '')
                                setPanelMode('code')
                                setPreviewOpen(true)
                              }}
                            >
                              Open files
                            </Button>
                          )}
                          {message.role === 'assistant' && (
                            <div className="mt-2 flex gap-1 text-zinc-500">
                              <Button variant="ghost" size="icon" aria-label="Copy response">
                                <Copy className="size-4" />
                              </Button>
                              <Button variant="ghost" size="icon" aria-label="Good response">
                                <ThumbsUp className="size-4" />
                              </Button>
                              <Button variant="ghost" size="icon" aria-label="Bad response">
                                <ThumbsDown className="size-4" />
                              </Button>
                            </div>
                          )}
                        </div>
                        {message.role === 'user' && (
                          <span className="grid size-9 shrink-0 place-items-center rounded-full bg-zinc-800 text-zinc-300">
                            <UserRound className="size-4" />
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {error && (
                  <p className="mb-4 rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-200" role="alert">
                    {error}
                  </p>
                )}

                <div className="mt-auto mb-4 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:flex lg:flex-wrap lg:justify-center">
                  {workspaceAgents.map((agent) => {
                    const Icon = agent.icon
                    const active = selectedAgent === agent.id
                    return (
                      <button
                        type="button"
                        className={`inline-flex h-9 items-center justify-center gap-2 rounded-lg border px-3 text-sm transition ${
                          active
                            ? 'border-blue-400/30 bg-blue-500/15 text-blue-100'
                            : 'border-white/8 bg-[#0d1118] text-zinc-400 hover:bg-white/[0.055] hover:text-zinc-100'
                        }`}
                        key={agent.id}
                        disabled={isSending || historyLoading}
                        onClick={() => {
                          setSelectedAgent(agent.id)
                          setError('')
                        }}
                      >
                        <Icon className="size-4" /> {agent.label}
                      </button>
                    )
                  })}
                </div>

                {selectedAgent === 'ppt' && (
                  <label className="mb-2 flex w-fit items-center gap-2 text-sm text-zinc-300">
                    Slides
                    <select
                      className="rounded-md border border-white/15 bg-[#0d1118] px-2 py-1 text-zinc-100"
                      value={slideCount}
                      disabled={isSending || historyLoading}
                      onChange={(event) => setSlideCount(Number(event.target.value))}
                    >
                      {Array.from({ length: 9 }, (_, index) => index + 2).map((count) => (
                        <option key={count} value={count}>{count}</option>
                      ))}
                    </select>
                  </label>
                )}

                {(selectedAgent === 'pdf' || (selectedAgent === 'auto' && (pendingPdf || attachedPdf))) && (
                  <p className="mb-2 min-w-0 truncate text-sm text-zinc-300" role="status">
                    {pendingPdf
                      ? `Ready to upload: ${pendingPdf.name}`
                      : attachedPdf
                        ? `Active PDF: ${attachedPdf.name}`
                        : 'Attach a PDF to ask questions about it.'}
                  </p>
                )}

                <form
                  className="flex items-end gap-2 rounded-2xl border border-white/12 bg-[#0d1118] p-2 shadow-2xl shadow-black/20 focus-within:border-blue-400/50"
                  onSubmit={sendMessage}
                >
                  <textarea
                    className="max-h-32 min-h-11 min-w-0 flex-1 resize-none overflow-hidden bg-transparent px-3 py-3 text-sm text-zinc-100 outline-none placeholder:text-zinc-600"
                    rows={1}
                    placeholder={
                      selectedAgent === 'pdf' ? 'Ask a question about your PDF...'
                        : selectedAgent === 'ppt' ? 'Enter a presentation topic...'
                          : 'Ask anything...'
                    }
                    maxLength={selectedAgent === 'ppt' ? 500 : undefined}
                    value={draft}
                    onChange={(event) => setDraft(event.target.value)}
                  />
                  {(selectedAgent === 'pdf' || selectedAgent === 'auto') && (
                    <label className="relative grid size-9 shrink-0 place-items-center rounded-md text-zinc-400 hover:bg-white/5 focus-within:ring-2 focus-within:ring-blue-400">
                      <Paperclip className="size-5" aria-hidden="true" />
                      <input
                        className="absolute inset-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
                        type="file"
                        accept=".pdf,application/pdf"
                        aria-label="Attach a PDF"
                        disabled={isSending || historyLoading}
                        onChange={(event) => {
                          const file = event.currentTarget.files?.[0]
                          event.currentTarget.value = ''
                          if (!file) return

                          if (!file.name.toLowerCase().endsWith('.pdf') || file.size > 10 * 1024 * 1024) {
                            setError('Choose a PDF file of 10 MB or smaller.')
                            return
                          }

                          setPendingPdf(file)
                          setError('')
                        }}
                      />
                    </label>
                  )}
                  <Button
                    className="bg-blue-600 text-white hover:bg-blue-500"
                    size="icon"
                    type="submit"
                    disabled={!draft.trim() || isSending || historyLoading}
                    aria-label="Send message"
                  >
                    {isSending ? <LoaderCircle className="size-4 animate-spin" /> : <Send className="size-4" />}
                  </Button>
                </form>
              </div>
            </div>
          </section>

          {previewOpen && (
            <aside className={`fixed inset-y-0 right-0 z-40 flex w-full flex-col border-l border-white/8 bg-[#0b0e14] ${panelExpanded ? '' : 'max-w-2xl lg:static lg:w-[48%] lg:max-w-none'}`}>
              <div className="flex h-14 items-center justify-between border-b border-white/8 px-4">
                <div className="flex items-center gap-1">
                  <Button variant={panelMode === 'code' ? 'secondary' : 'ghost'} aria-pressed={panelMode === 'code'} onClick={() => setPanelMode('code')}>
                    <Code2 className="size-4" /> Code
                  </Button>
                  <Button variant={panelMode === 'preview' ? 'secondary' : 'ghost'} aria-pressed={panelMode === 'preview'} onClick={() => setPanelMode('preview')}>
                    Preview
                  </Button>
                </div>
                <div className="flex items-center gap-1">
                  <Button variant="ghost" size="icon" aria-label={panelExpanded ? 'Restore panel size' : 'Expand preview'} onClick={() => setPanelExpanded((expanded) => !expanded)}>
                    <Maximize2 className="size-4" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon"
                    onClick={() => setPreviewOpen(false)}
                    aria-label="Close preview"
                  >
                    <X className="size-4" />
                  </Button>
                </div>
              </div>

              {panelMode === 'preview' ? (
                previewDocument ? (
                  <iframe
                    title="Generated app preview"
                    className="min-h-0 w-full flex-1 bg-white"
                    sandbox="allow-scripts"
                    referrerPolicy="no-referrer"
                    srcDoc={previewDocument}
                  />
                ) : (
                  <p className="p-6 text-sm text-zinc-400">
                    Preview needs an HTML file. Use Code to inspect the generated files.
                  </p>
                )
              ) : (
              <div className="flex min-h-0 flex-1">
                <div className="w-44 shrink-0 border-r border-white/8 p-3">
                  <p className="px-2 pb-3 text-xs font-medium text-zinc-500">Files</p>
                  {codingFiles.map((file) => (
                    <button
                      type="button"
                      className={`flex w-full items-center gap-2 rounded-lg px-2 py-2 text-sm ${
                        activeFile === file.name
                          ? 'bg-blue-500/15 text-blue-200'
                          : 'text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200'
                      }`}
                      key={file.name}
                      onClick={() => setActiveFile(file.name)}
                    >
                      <FileText className="size-4" /> {file.name}
                    </button>
                  ))}
                  {codingFiles.length === 0 && (
                    <p className="px-2 py-3 text-xs leading-relaxed text-zinc-500">
                      This response contains an explanation without generated files.
                    </p>
                  )}
                </div>
                <div className="min-w-0 flex-1 overflow-auto bg-[#080b10]">
                  <div className="sticky top-0 flex h-10 items-center border-b border-white/8 bg-[#0b0e14] px-4 text-xs text-zinc-400">
                    <Code2 className="mr-2 size-3.5 text-blue-300" /> {activeFile}
                  </div>
                  {selectedFile ? (
                    <pre className="min-w-max p-5 font-mono text-[13px] leading-6 text-zinc-300">
                      <code>{selectedFile.content}</code>
                    </pre>
                  ) : (
                    <div className="grid h-full place-items-center p-6 text-center">
                      <p className="max-w-xs text-sm text-zinc-500">
                        The coding agent returned an explanation without generated files.
                      </p>
                    </div>
                  )}
                </div>
              </div>
              )}
            </aside>
          )}
        </div>
      </main>
      {paymentOpen && (
        <PaymentPage
          user={user}
          selectedPlan={selectedPlan}
          embedded
          onClose={onClosePayment}
          onAccountUpdated={setBillingAccount}
        />
      )}
      </div>
  )
}

export default function App() {
  const [user, setUser] = useState<User | null | undefined>(undefined)
  const [page, setPage] = useState<Page>(() =>
    window.location.pathname === '/payment' ? 'payment' : 'landing',
  )
  const [selectedPlan, setSelectedPlan] = useState<PlanId>(() => {
    const requestedPlan = new URLSearchParams(window.location.search).get('plan')
    return isPlanId(requestedPlan) ? requestedPlan : 'free'
  })
  const [paymentOpen, setPaymentOpen] = useState(false)

  useEffect(() => {
    return onAuthStateChanged(auth, (nextUser) => {
      setUser(nextUser)
      if (nextUser) {
        const pendingRoute = sessionStorage.getItem('benchwork.pendingRoute')
        if (pendingRoute) {
          const pendingUrl = new URL(pendingRoute, window.location.origin)
          const plan = pendingUrl.searchParams.get('plan')
          if (pendingUrl.origin === window.location.origin && pendingUrl.pathname === '/payment' && isPlanId(plan)) {
            setSelectedPlan(plan)
            setPage('payment')
            window.history.replaceState({}, '', pendingUrl.pathname + pendingUrl.search)
          } else {
            setPage('workspace')
            window.history.replaceState({}, '', '/')
          }
          sessionStorage.removeItem('benchwork.pendingRoute')
          sessionStorage.removeItem('benchwork.pendingPlan')
          return
        }

        if (window.location.pathname === '/payment') {
          const plan = new URLSearchParams(window.location.search).get('plan')
          setSelectedPlan(isPlanId(plan) ? plan : 'free')
          setPage('payment')
        } else {
          setPage('workspace')
          const path = window.location.pathname
          if (path === '/login' || path === '/signup') {
            window.history.replaceState(window.history.state, '', '/')
          }
        }
        return
      }

      if (window.location.pathname === '/payment') {
        const plan = new URLSearchParams(window.location.search).get('plan')
        const route = `/payment?plan=${isPlanId(plan) ? plan : 'free'}`
        sessionStorage.setItem('benchwork.pendingRoute', route)
        sessionStorage.setItem('benchwork.pendingPlan', isPlanId(plan) ? plan : 'free')
        setSelectedPlan(isPlanId(plan) ? plan : 'free')
        setPage('login')
      }
    })
  }, [])

  function navigate(nextPage: Page) {
    setPage(nextPage)
    const path = nextPage === 'payment'
      ? `/payment?plan=${selectedPlan}`
      : nextPage === 'landing' || nextPage === 'workspace'
        ? '/'
        : `/${nextPage}`
    window.history.pushState({}, '', path)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  function selectPlan(planId: PlanId) {
    setSelectedPlan(planId)
    if (!user) {
      const route = `/payment?plan=${planId}`
      sessionStorage.setItem('benchwork.pendingRoute', route)
      sessionStorage.setItem('benchwork.pendingPlan', planId)
      navigate('login')
      return
    }

    setPage('payment')
    window.history.pushState({}, '', `/payment?plan=${planId}`)
  }

  function closePayment() {
    sessionStorage.removeItem('benchwork.pendingRoute')
    sessionStorage.removeItem('benchwork.pendingPlan')
    setPaymentOpen(false)
    setPage('workspace')
    window.history.pushState({}, '', '/')
  }

  async function logout() {
    await signOut(auth)
    setPage('landing')
  }

  if (user === undefined) {
    return (
      <main className="grid min-h-dvh place-items-center bg-[#07090d] text-zinc-400">
        <div className="flex items-center gap-3" role="status">
          <span className="size-2 animate-pulse rounded-full bg-blue-400" />
          Loading BenchWork…
        </div>
      </main>
    )
  }

  if (user && page === 'workspace') {
    return (
      <>
        <Workspace
          key={user.uid}
          user={user}
          onLogout={logout}
          onOpenPricing={() => setPaymentOpen(true)}
          paymentOpen={paymentOpen}
          selectedPlan={selectedPlan}
          onClosePayment={closePayment}
        />
      </>
    )
  }

  if (user && page === 'payment') {
    return (
      <PaymentPage
        user={user}
        selectedPlan={selectedPlan}
        embedded={false}
        onClose={closePayment}
        onAccountUpdated={() => undefined}
      />
    )
  }

  if (page === 'login' || page === 'signup') {
    return <AuthPage mode={page} onNavigate={navigate} />
  }

  return <LandingPage onNavigate={navigate} onSelectPlan={selectPlan} />
}
