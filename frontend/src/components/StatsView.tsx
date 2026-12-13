import { useEffect, useState } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  LabelList,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api, type InsightsResponse, type Stats } from '../api'
import { Markdown } from './Markdown'

// Validated with the dataviz palette checker (light surface): slot 1 and slot 2.
const INCOME = '#2a78d6'
const EXPENSES = '#eb6834'
const GRID = '#e2e8f0'
const INK_MUTED = '#64748b'

const money = (value: string | number | null | undefined, digits = 2) =>
  value === null || value === undefined
    ? '—'
    : `${Number(value).toLocaleString('he-IL', { minimumFractionDigits: digits, maximumFractionDigits: digits })} ₪`

const compact = (value: number) => Number(value).toLocaleString('he-IL', { maximumFractionDigits: 0 })

interface Props {
  sessionId: string
  // Kept by the parent so switching tabs does not ask the agent again.
  insights: InsightsResponse | null
  onInsights: (value: InsightsResponse | null) => void
}

export function StatsView({ sessionId, insights, onInsights }: Props) {
  const [stats, setStats] = useState<Stats | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [insightsLoading, setInsightsLoading] = useState(false)
  const [insightsError, setInsightsError] = useState<string | null>(null)

  useEffect(() => {
    api.stats(sessionId).then(setStats, (e: Error) => setError(e.message))
  }, [sessionId])

  async function loadInsights() {
    setInsightsLoading(true)
    setInsightsError(null)
    try {
      onInsights(await api.insights(sessionId))
    } catch (e) {
      setInsightsError((e as Error).message)
    } finally {
      setInsightsLoading(false)
    }
  }

  useEffect(() => {
    if (!insights) void loadInsights()
    // Load once per file. The refresh button asks again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId])

  if (error) return <div className="rounded-xl border border-red-200 bg-red-50 p-4 text-red-800">{error}</div>
  if (!stats) return <div className="p-10 text-center text-slate-500">מחשב סטטיסטיקות...</div>

  const { kpis } = stats
  const change = kpis.expenses_change_percent === null ? null : Number(kpis.expenses_change_percent)
  const monthly = stats.monthly.map((m) => ({
    label: m.partial ? `${m.month} (חלקי)` : m.month,
    הכנסות: Number(m.income),
    הוצאות: Number(m.expenses),
  }))
  const categories = stats.categories.map((c) => ({
    name: c.category,
    amount: Number(c.amount),
    share: c.share_percent ? `${c.share_percent}%` : '',
  }))
  const recurring = stats.recurring.recurring ?? []

  return (
    <div className="space-y-4 pb-4">
      <div>
        <h2 className="text-xl font-bold text-slate-900">ניתוח חודש {stats.analysis_month ?? '—'}</h2>
        <p className="text-sm text-slate-500">
          {stats.analysis_month_partial
            ? 'זה החודש היחיד בקובץ, והוא חלקי.'
            : 'החודש המלא האחרון בקובץ.'}{' '}
          כל המספרים מחושבים בקוד, על ידי אותם כלים שהסוכן משתמש בהם.
        </p>
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Tile label="הכנסות" value={money(kpis.income)} />
        <Tile
          label="הוצאות"
          value={money(kpis.expenses)}
          note={
            change === null || !stats.previous_month
              ? undefined
              : `${change < 0 ? '▼ ירידה' : change > 0 ? '▲ עלייה' : 'ללא שינוי'} של ${Math.abs(change).toFixed(2)}% מול ${stats.previous_month}`
          }
        />
        <Tile label="יתרה (הכנסות פחות הוצאות)" value={money(kpis.balance)} />
        <Tile
          label="שיעור חיסכון"
          value={kpis.savings_rate_percent === null ? '—' : `${kpis.savings_rate_percent}%`}
          note="היתרה מתוך ההכנסות"
        />
      </div>

      <Card
        title="ניתוח הסוכן"
        action={
          <button
            type="button"
            onClick={loadInsights}
            disabled={insightsLoading}
            className="rounded-lg border border-slate-300 px-3 py-1 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            רענון
          </button>
        }
      >
        {insightsLoading && (
          <div className="space-y-2" aria-label="הסוכן כותב ניתוח">
            <div className="h-3 w-11/12 animate-pulse rounded bg-slate-200" />
            <div className="h-3 w-9/12 animate-pulse rounded bg-slate-200" />
            <div className="h-3 w-10/12 animate-pulse rounded bg-slate-200" />
            <p className="pt-1 text-xs text-slate-500">הסוכן מפעיל את הכלים וכותב ניתוח קצר. זה יכול לקחת עד דקה...</p>
          </div>
        )}
        {!insightsLoading && insightsError && <p className="text-sm text-red-700">{insightsError}</p>}
        {!insightsLoading && insights && (
          <>
            <Markdown text={insights.text} />
            {insights.warnings.map((w) => (
              <p key={w} className="mt-2 rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900">
                ⚠ {w}
              </p>
            ))}
          </>
        )}
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="הכנסות מול הוצאות לפי חודש">
          <div className="h-64" dir="ltr">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={monthly} barGap={2} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
                <CartesianGrid vertical={false} stroke={GRID} />
                <XAxis dataKey="label" tick={{ fill: INK_MUTED, fontSize: 12 }} tickLine={false} axisLine={{ stroke: GRID }} />
                <YAxis tickFormatter={compact} tick={{ fill: INK_MUTED, fontSize: 12 }} tickLine={false} axisLine={false} width={56} />
                <Tooltip formatter={(value) => money(Number(value))} cursor={{ fill: '#f1f5f9' }} />
                <Legend wrapperStyle={{ fontSize: 13 }} />
                <Bar dataKey="הכנסות" fill={INCOME} radius={[4, 4, 0, 0]} maxBarSize={28} />
                <Bar dataKey="הוצאות" fill={EXPENSES} radius={[4, 4, 0, 0]} maxBarSize={28} />
              </BarChart>
            </ResponsiveContainer>
          </div>
          <details className="mt-2 text-sm">
            <summary className="cursor-pointer text-xs text-slate-500">הצגה כטבלה</summary>
            <table className="mt-2 w-full text-sm">
              <thead className="text-xs text-slate-500">
                <tr>
                  <th className="py-1 text-start font-medium">חודש</th>
                  <th className="py-1 text-start font-medium">הכנסות</th>
                  <th className="py-1 text-start font-medium">הוצאות</th>
                  <th className="py-1 text-start font-medium">יתרה</th>
                </tr>
              </thead>
              <tbody>
                {stats.monthly.map((m) => (
                  <tr key={m.month} className="border-t border-slate-100">
                    <td className="py-1">{m.partial ? `${m.month} (חלקי)` : m.month}</td>
                    <td className="py-1 tabular-nums">{money(m.income)}</td>
                    <td className="py-1 tabular-nums">{money(m.expenses)}</td>
                    <td className="py-1 tabular-nums">{money(m.balance)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
        </Card>

        <Card title={`הוצאות לפי קטגוריה, ${stats.analysis_month ?? ''}`}>
          {/* SVG text anchors flip inside an RTL page, so the chart itself is LTR;
              the bars still grow from the right, next to the Hebrew labels. */}
          <div dir="ltr" style={{ height: Math.max(160, categories.length * 34) }}>
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={categories} layout="vertical" margin={{ top: 0, right: 8, left: 48, bottom: 0 }}>
                <CartesianGrid horizontal={false} stroke={GRID} />
                <XAxis type="number" reversed tickFormatter={compact} tick={{ fill: INK_MUTED, fontSize: 12 }} tickLine={false} axisLine={false} />
                <YAxis type="category" dataKey="name" orientation="right" width={92} tick={{ fill: '#334155', fontSize: 13 }} tickLine={false} axisLine={false} />
                <Tooltip formatter={(value) => [money(Number(value)), 'סכום']} cursor={{ fill: '#f1f5f9' }} />
                <Bar dataKey="amount" fill={INCOME} radius={[4, 0, 0, 4]} maxBarSize={20}>
                  <LabelList dataKey="share" content={ShareLabel} />
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        </Card>
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="התראות">
          {stats.anomalies.length === 0 && stats.duplicates.length === 0 && (
            <p className="text-sm text-slate-500">לא נמצאו חריגות או חיובים כפולים.</p>
          )}
          <ul className="space-y-2 text-sm">
            {stats.anomalies.map((a) => (
              <li key={`a${a.id}`} className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-amber-900">
                <span className="font-semibold">⚠ הוצאה חריגה:</span> {a.description}, {money(a.amount)} ({a.date}). {a.reason}
              </li>
            ))}
            {stats.duplicates.map((d) => (
              <li key={`d${d.description}${d.transactions[0]?.id}`} className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-amber-900">
                <span className="font-semibold">⚠ חיוב כפול אפשרי:</span> {d.description}, {d.charges} חיובים של {money(d.amount)} (
                {d.transactions.map((t) => t.date).join(', ')})
              </li>
            ))}
          </ul>
          <p className="mt-3 text-xs text-slate-500">חריגה היא סימן סטטיסטי בלבד, ולא הוכחה לטעות או להונאה.</p>
        </Card>

        <Card title="ההוצאות הגדולות בחודש">
          <ol className="space-y-1.5 text-sm">
            {stats.top_expenses.map((t, index) => (
              <li key={t.id} className="flex items-baseline justify-between gap-3 border-b border-slate-100 pb-1.5 last:border-0">
                <span className="min-w-0 truncate">
                  <span className="text-slate-400">{index + 1}. </span>
                  {t.description} <span className="text-xs text-slate-500">({t.category})</span>
                </span>
                <span className="shrink-0 tabular-nums font-medium">
                  {money(t.amount)}
                  {t.share_of_expenses_percent && <span className="ms-1 text-xs text-slate-500">{t.share_of_expenses_percent}%</span>}
                </span>
              </li>
            ))}
          </ol>
        </Card>
      </div>

      <Card title="הוצאות קבועות">
        {recurring.length === 0 ? (
          <p className="text-sm text-slate-500">לא זוהו הוצאות קבועות (צריך אותו חיוב ב-3 חודשים לפחות).</p>
        ) : (
          <>
            <table className="w-full text-sm">
              <thead className="text-xs text-slate-500">
                <tr>
                  <th className="py-1 text-start font-medium">תיאור</th>
                  <th className="py-1 text-start font-medium">קטגוריה</th>
                  <th className="py-1 text-start font-medium">סכום טיפוסי</th>
                  <th className="py-1 text-start font-medium">חודשים</th>
                </tr>
              </thead>
              <tbody>
                {recurring.map((r) => (
                  <tr key={r.description} className="border-t border-slate-100">
                    <td className="py-1.5">{r.description}</td>
                    <td className="py-1.5 text-slate-600">{r.category}</td>
                    <td className="py-1.5 tabular-nums">{money(r.typical_amount)}</td>
                    <td className="py-1.5 text-slate-600">{r.months.length}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="mt-3 text-sm font-semibold text-slate-800">
              סך ההוצאות הקבועות בחודש (הערכה): {money(stats.recurring.estimated_monthly_total)}
            </p>
          </>
        )}
      </Card>
    </div>
  )
}

// The share label at the far end of a bar. With a reversed axis the bar grows to
// the left, so its far end is the smaller x of the two edges.
function ShareLabel(props: { x?: number | string; y?: number | string; width?: number | string; height?: number | string; value?: unknown }) {
  const x = Number(props.x ?? 0)
  const width = Number(props.width ?? 0)
  const y = Number(props.y ?? 0) + Number(props.height ?? 0) / 2
  return (
    <text x={Math.min(x, x + width) - 6} y={y} textAnchor="end" dominantBaseline="middle" fill={INK_MUTED} fontSize={12}>
      {String(props.value ?? '')}
    </text>
  )
}

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <p className="text-xs text-slate-500">{label}</p>
      <p className="mt-1 text-xl font-bold tabular-nums text-slate-900 sm:text-2xl">{value}</p>
      {note && <p className="mt-1 text-xs text-slate-500">{note}</p>}
    </div>
  )
}

function Card({ title, action, children }: { title: string; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:p-5">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h3 className="font-semibold text-slate-900">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  )
}
