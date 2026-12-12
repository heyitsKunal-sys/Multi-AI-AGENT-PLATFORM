import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';

import { apiUrl } from './api';
import { auth } from './firebase';

type ChatResponse = {
  reply: string;
};

type SavedTurn = {
  id: string;
  message: string;
  reply: string;
};

type Message = {
  id: string;
  role: 'user' | 'assistant';
  content: string;
};

type ConversationSummary = {
  id: string | null;
  title: string;
};

type ConversationProps = {
  conversationId: string | null;
  onTurnSaved: () => void;
};

const EARLIER_CHAT_KEY = 'earlier';

const primaryButton =
  'rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white transition hover:bg-blue-500 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-400 disabled:cursor-not-allowed disabled:opacity-50';

async function chatFetch(
  path: string,
  options: RequestInit = {},
): Promise<Response> {
  const user = auth.currentUser;

  if (!user) {
    throw new Error('Log in to use the chat.');
  }

  const token = await user.getIdToken();
  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);

  return fetch(apiUrl(path), { ...options, headers });
}

export default function Chat() {
  const [conversationId, setConversationId] = useState<string | null>(() => {
    const selected = new URLSearchParams(window.location.search).get(
      'conversation_id',
    );

    return selected === EARLIER_CHAT_KEY
      ? null
      : selected || crypto.randomUUID();
  });

  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [listStatus, setListStatus] =
    useState<'loading' | 'ready' | 'error'>('loading');
  const [listVersion, setListVersion] = useState(0);

  useEffect(() => {
    const url = new URL(window.location.href);
    url.searchParams.set('conversation_id', conversationId ?? EARLIER_CHAT_KEY);
    window.history.replaceState(window.history.state, '', url);
  }, [conversationId]);

  useEffect(() => {
    const controller = new AbortController();

    async function loadConversations() {
      try {
        const response = await chatFetch('/chat/conversations', {
          signal: controller.signal,
        });

        if (!response.ok) {
          throw new Error(`Could not load conversations (HTTP ${response.status}).`);
        }

        const savedConversations: ConversationSummary[] = await response.json();
        if (controller.signal.aborted) return;

        setConversations(savedConversations);
        setListStatus('ready');
      } catch {
        if (!controller.signal.aborted) {
          setListStatus('error');
        }
      }
    }

    void loadConversations();
    return () => controller.abort();
  }, [listVersion]);

  const selectedTitle = conversations.find(
    (conversation) => conversation.id === conversationId,
  )?.title;

  return (
    <main className="mx-auto grid w-full max-w-6xl grid-cols-1 overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 text-left font-sans text-slate-100 md:grid-cols-[15rem_minmax(0,1fr)]">
      <aside className="min-w-0 border-b border-slate-800 bg-slate-900/70 p-4 md:border-r md:border-b-0">
        <button
          className={`${primaryButton} w-full`}
          type="button"
          onClick={() => setConversationId(crypto.randomUUID())}
        >
          + New Chat
        </button>

        <h2 className="mt-6 mb-2 px-2 text-sm font-medium text-slate-400">
          Recent chats
        </h2>

        {listStatus === 'loading' && (
          <p className="px-2 text-sm text-slate-400" role="status">
            Loading chats…
          </p>
        )}

        {listStatus === 'ready' && conversations.length === 0 && (
          <p className="px-2 text-sm text-slate-400">No saved chats yet.</p>
        )}

        {listStatus === 'error' && (
          <div className="px-2 text-sm">
            <p className="text-rose-300" role="alert">
              Could not load saved chats.
            </p>
            <button
              className="mt-2 text-blue-300 underline underline-offset-4"
              type="button"
              onClick={() => setListVersion((previous) => previous + 1)}
            >
              Retry
            </button>
          </div>
        )}

        <nav
          className="grid max-h-36 gap-1 overflow-y-auto md:max-h-[65dvh]"
          aria-label="Saved conversations"
        >
          {conversations.map((conversation) => (
            <button
              key={conversation.id ?? EARLIER_CHAT_KEY}
              className="w-full truncate rounded-lg px-2.5 py-2 text-left text-sm text-slate-300 transition hover:bg-slate-800 aria-[current=true]:bg-slate-800 aria-[current=true]:text-white"
              type="button"
              title={conversation.title}
              aria-current={
                conversation.id === conversationId ? 'true' : undefined
              }
              onClick={() => setConversationId(conversation.id)}
            >
              {conversation.title}
            </button>
          ))}
        </nav>
      </aside>

      <section
        className="flex min-h-[60dvh] min-w-0 flex-col gap-4 p-4 md:min-h-[78dvh] md:p-6"
        aria-label="Active chat"
      >
        <h1 className="break-words text-lg font-semibold">
          {selectedTitle ?? 'Chat Agent'}
        </h1>

        <Conversation
          key={conversationId ?? EARLIER_CHAT_KEY}
          conversationId={conversationId}
          onTurnSaved={() => setListVersion((previous) => previous + 1)}
        />
      </section>
    </main>
  );
}

function Conversation({ conversationId, onTurnSaved }: ConversationProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [draft, setDraft] = useState('');
  const [messages, setMessages] = useState<Message[]>([]);
  const [historyStatus, setHistoryStatus] =
    useState<'loading' | 'ready' | 'error'>('loading');
  const [error, setError] = useState('');
  const [isSending, setIsSending] = useState(false);

  const path = conversationId
    ? `/chat?${new URLSearchParams({ conversation_id: conversationId })}`
    : '/chat';

  useEffect(() => {
    const controller = new AbortController();

    async function loadHistory() {
      try {
        const response = await chatFetch(path, { signal: controller.signal });

        if (!response.ok) {
          throw new Error(`Could not load chat history (HTTP ${response.status}).`);
        }

        const turns: SavedTurn[] = await response.json();
        if (controller.signal.aborted) return;

        setMessages(
          turns.flatMap<Message>((turn) => [
            { id: `${turn.id}-user`, role: 'user', content: turn.message },
            { id: `${turn.id}-assistant`, role: 'assistant', content: turn.reply },
          ]),
        );
        setHistoryStatus('ready');
      } catch (error) {
        if (controller.signal.aborted) return;

        setError(
          error instanceof Error ? error.message : 'Could not load chat history.',
        );
        setHistoryStatus('error');
      }
    }

    void loadHistory();
    return () => controller.abort();
  }, [path]);

  useEffect(() => {
    if (historyStatus === 'ready') {
      inputRef.current?.focus();
    }
  }, [historyStatus]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();

    const text = draft.trim();
    if (!text || isSending || historyStatus !== 'ready') return;

    const userMessage: Message = {
      id: crypto.randomUUID(),
      role: 'user',
      content: text,
    };

    setMessages((previous) => [...previous, userMessage]);
    setDraft('');
    setError('');
    setIsSending(true);

    try {
      const response = await chatFetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text }),
      });

      if (!response.ok) {
        throw new Error(`Could not send the message (HTTP ${response.status}).`);
      }

      const data: ChatResponse = await response.json();
      const assistantMessage: Message = {
        id: crypto.randomUUID(),
        role: 'assistant',
        content: data.reply,
      };

      setMessages((previous) => [...previous, assistantMessage]);
      onTurnSaved();
    } catch (error) {
      setMessages((previous) =>
        previous.filter((message) => message.id !== userMessage.id),
      );
      setDraft(text);
      setError(
        error instanceof Error ? error.message : 'Could not send the message.',
      );
    } finally {
      setIsSending(false);
    }
  }

  return (
    <>
      {historyStatus === 'loading' && (
        <p className="text-sm text-slate-400" role="status">
          Loading chat history…
        </p>
      )}

      <section
        className="flex max-h-[55dvh] min-h-0 flex-1 flex-col gap-3 overflow-y-auto"
        role="log"
        aria-label="Conversation"
      >
        {messages.map((message) => (
          <article
            key={message.id}
            className={`max-w-[90%] break-words rounded-xl px-4 py-3 text-sm md:max-w-[85%] ${
              message.role === 'user'
                ? 'self-end bg-blue-950 text-blue-100'
                : 'self-start bg-slate-900 text-slate-100'
            }`}
          >
            <strong className="text-xs font-semibold">
              {message.role === 'user' ? 'You' : 'Chat Agent'}
            </strong>
            <p className="mt-1 whitespace-pre-wrap leading-relaxed">
              {message.content}
            </p>
          </article>
        ))}
      </section>

      {error && (
        <p className="text-sm text-rose-300" role="alert">
          {error}
        </p>
      )}

      <form className="mt-auto" onSubmit={handleSubmit}>
        <label className="sr-only" htmlFor="message">
          Message
        </label>

        <div className="flex gap-2 rounded-xl border border-slate-800 bg-slate-900 p-2 focus-within:border-blue-500">
          <input
            ref={inputRef}
            id="message"
            className="min-w-0 flex-1 bg-transparent px-2 text-sm text-slate-100 outline-none placeholder:text-slate-400"
            placeholder="Type a message"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={4000}
            disabled={isSending || historyStatus !== 'ready'}
          />
          <button
            className={primaryButton}
            type="submit"
            disabled={isSending || historyStatus !== 'ready' || !draft.trim()}
          >
            {isSending ? 'Sending…' : 'Send'}
          </button>
        </div>
      </form>
    </>
  );
}