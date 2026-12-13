// Calls to the FastAPI server. Every error becomes an Error with a Hebrew message.

export interface DatasetInfo {
  session_id: string
  filename: string
  rows_read: number
  rows_loaded: number
  rows_skipped: number
  skip_reasons: Record<string, number>
  excluded_transfers: number
  column_mapping: Record<string, string>
  period: string | null
  months: string[]
  last_month: string | null
  last_month_partial: boolean
  categories: string[]
  warnings: string[]
}

export interface ToolInfo {
  name: string
  success: boolean
  executed: boolean
  summary: string
  duration_ms: number
}

export interface ChatResponse {
  answer: string
  warnings: string[]
  stopped_reason: 'final' | 'max_steps' | 'repeated_call' | 'error'
  tools: ToolInfo[]
  models: string[]
}

export interface TransactionRow {
  id: number
  date: string
  description: string
  amount: string
  category: string
  kind: 'income' | 'expense'
  flags: string[]
}

export interface CategoryTotal {
  category: string
  amount: string
  share_percent: string | null
  transaction_count: number
}

export interface Stats {
  analysis_month: string | null
  analysis_month_partial: boolean
  previous_month: string | null
  kpis: {
    income: string | null
    expenses: string | null
    balance: string | null
    savings_rate_percent: string | null
    expenses_change_percent: string | null
  }
  monthly: { month: string; income: string; expenses: string; balance: string; partial: boolean }[]
  categories: CategoryTotal[]
  top_expenses: { id: number; date: string; description: string; amount: string; category: string; share_of_expenses_percent: string | null }[]
  anomalies: { id: number; date: string; description: string; amount: string; category: string; reason: string }[]
  duplicates: { description: string; amount: string; charges: number; extra_amount: string; transactions: { id: number; date: string }[] }[]
  recurring: {
    recurring?: { description: string; category: string; typical_amount: string; months: string[]; occurrences: number }[]
    estimated_monthly_total?: string
  }
}

export interface InsightsResponse {
  text: string
  warnings: string[]
  ok: boolean
}

export interface ReportResponse {
  report: string | null
  message: string
  tools: ToolInfo[]
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, init)
  } catch {
    throw new Error('אין חיבור לשרת. ודאו שהשרת רץ ונסו שוב.')
  }
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = body && typeof body.detail === 'string' ? body.detail : null
    throw new Error(detail ?? `שגיאה מהשרת (${response.status}).`)
  }
  return body as T
}

const json = (data: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(data),
})

export const api = {
  upload(file: File) {
    const form = new FormData()
    form.append('file', file)
    return request<DatasetInfo>('/api/session/upload', { method: 'POST', body: form })
  },
  sample: () => request<DatasetInfo>('/api/session/sample', { method: 'POST' }),
  chat: (sessionId: string, message: string) =>
    request<ChatResponse>('/api/chat', json({ session_id: sessionId, message })),
  reset: (sessionId: string) =>
    request<{ ok: boolean }>(`/api/session/${sessionId}/reset`, { method: 'POST' }),
  report: (sessionId: string) => request<ReportResponse>('/api/report', json({ session_id: sessionId })),
  transactions: (sessionId: string) => request<TransactionRow[]>(`/api/session/${sessionId}/transactions`),
  stats: (sessionId: string) => request<Stats>(`/api/session/${sessionId}/stats`),
  insights: (sessionId: string) =>
    request<InsightsResponse>(`/api/session/${sessionId}/insights`, { method: 'POST' }),
}

// Hebrew names for the agent's tools, shown in "how I got this answer".
export const TOOL_LABELS: Record<string, string> = {
  get_financial_summary: 'סיכום הכנסות והוצאות',
  spending_by_category: 'הוצאות לפי קטגוריה',
  search_transactions: 'חיפוש עסקאות',
  find_anomalies: 'איתור חריגות',
  top_expenses: 'ההוצאות הגדולות',
  compare_months: 'השוואת חודשים',
  find_recurring_transactions: 'הוצאות קבועות',
  detect_duplicates: 'חיובים כפולים',
  get_transaction: 'פרטי עסקה',
  load_skill: 'טעינת תחום מומחיות',
}
