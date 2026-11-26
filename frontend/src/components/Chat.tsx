import { useEffect, useRef, useState } from 'react'
import { TOOL_LABELS, type ToolInfo } from '../api'
import { Markdown } from './Markdown'

export interface ChatMessage {
  role: 'user' | 'assistant' | 'error'
  text: string
  warnings?: string[]
  tools?: ToolInfo[]
}

interface Props {
  messages: ChatMessage[]
  thinking: boolean
  onSend: (text: string) => void
}

const SUGGESTIONS = [
  'מה המצב הכללי שלי בחודש המלא האחרון?',
  'על מה הוצאתי הכי הרבה?',
  'יש משהו חריג או חיוב כפול?',
  'מהן ההוצאות הקבועות שלי?',
]

export function Chat({ messages, thinking, onSend }: Props) {
  const [draft, setDraft] = useState('')
  const bottom = useRef<HTMLDivElement>(null)

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, thinking])

  function send(text: string) {
    const clean = text.trim()
    if (!clean || thinking) return
    onSend(clean)
    setDraft('')
  }

  return (
    <section className="flex min-h-0 flex-1 flex-col rounded-2xl border border-slate-200 bg-white shadow-sm">
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4 sm:p-6" aria-live="polite">
        {messages.length === 0 && (
          <div className="py-8 text-center">
            <p className="text-lg font-semibold text-slate-800">מה תרצו לדעת?</p>
            <p className="mt-1 text-sm text-slate-500">אפשר לשאול כל שאלה על הקובץ, או לבחור דוגמה:</p>
            <div className="mt-4 flex flex-wrap justify-center gap-2">
              {SUGGESTIONS.map((question) => (
                <button
                  key={question}
                  type="button"
                  onClick={() => send(question)}
                  className="rounded-full border border-emerald-200 bg-emerald-50 px-4 py-2 text-sm text-emerald-800 transition hover:bg-emerald-100"
                >
                  {question}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((message, index) => (
          <Bubble key={index} message={message} />
        ))}

        {thinking && (
          <div className="flex items-center gap-3 text-sm text-slate-500">
            <span className="flex gap-1" aria-hidden>
              <span className="h-2 w-2 animate-bounce rounded-full bg-emerald-500 [animation-delay:-0.3s]" />
              <span className="h-2 w-2 animate-bounce rounded-full bg-emerald-500 [animation-delay:-0.15s]" />
              <span className="h-2 w-2 animate-bounce rounded-full bg-emerald-500" />
            </span>
            הסוכן בודק את הנתונים. זה יכול לקחת עד דקה...
          </div>
        )}
        <div ref={bottom} />
      </div>

      <form
        className="flex gap-2 border-t border-slate-200 p-3"
        onSubmit={(event) => {
          event.preventDefault()
          send(draft)
        }}
      >
        <label htmlFor="question" className="sr-only">
          שאלה לסוכן
        </label>
        <textarea
          id="question"
          value={draft}
          rows={1}
          maxLength={1000}
          placeholder="למשל: כמה הוצאתי על מסעדות באוקטובר?"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault()
              send(draft)
            }
          }}
          className="max-h-32 min-h-11 flex-1 resize-none rounded-xl border border-slate-300 px-4 py-2.5 outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100"
        />
        <button
          type="submit"
          disabled={thinking || !draft.trim()}
          className="rounded-xl bg-emerald-600 px-5 font-semibold text-white transition hover:bg-emerald-700 disabled:opacity-50"
        >
          שליחה
        </button>
      </form>
    </section>
  )
}

function Bubble({ message }: { message: ChatMessage }) {
  if (message.role === 'user') {
    return (
      <div className="flex justify-start">
        <div className="max-w-[85%] whitespace-pre-line rounded-2xl rounded-ss-sm bg-emerald-600 px-4 py-2.5 text-white">
          {message.text}
        </div>
      </div>
    )
  }
  if (message.role === 'error') {
    return (
      <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800" role="alert">
        {message.text}
      </div>
    )
  }
  const tools = (message.tools ?? []).filter((tool) => tool.executed)
  return (
    <div className="flex justify-end">
      <div className="max-w-[92%] rounded-2xl rounded-se-sm border border-slate-200 bg-slate-50 px-4 py-3">
        <Markdown text={message.text} />
        {message.warnings?.map((warning) => (
          <p key={warning} className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
            ⚠ {warning}
          </p>
        ))}
        {tools.length > 0 && (
          <details className="mt-2 text-xs text-slate-500">
            <summary className="cursor-pointer select-none hover:text-slate-700">
              איך הגעתי לתשובה ({tools.length} {tools.length === 1 ? 'בדיקה' : 'בדיקות'})
            </summary>
            <ul className="mt-2 space-y-1">
              {tools.map((tool, index) => (
                <li key={index} className="flex gap-2">
                  <span className={tool.success ? 'text-emerald-600' : 'text-red-500'}>{tool.success ? '✓' : '✗'}</span>
                  <span>{TOOL_LABELS[tool.name] ?? tool.name}</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </div>
  )
}
