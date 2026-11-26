import { useEffect, useMemo, useState } from 'react'
import { api, type TransactionRow } from '../api'

interface Props {
  sessionId: string
  filename: string
  months: string[]
  onClose: () => void
}

const FLAG_LABELS: Record<string, string> = {
  transfer: 'העברה (לא נספרת)',
  refund: 'החזר',
  foreign_currency: 'מטבע חוץ (לא נספר)',
}

const shekels = (value: number) =>
  value.toLocaleString('he-IL', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export function FileView({ sessionId, filename, months, onClose }: Props) {
  const [rows, setRows] = useState<TransactionRow[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [month, setMonth] = useState('')

  useEffect(() => {
    api.transactions(sessionId).then(setRows, (e: Error) => setError(e.message))
  }, [sessionId])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const shown = useMemo(() => {
    const term = search.trim().toLowerCase()
    return (rows ?? []).filter(
      (row) =>
        (!month || row.date.startsWith(month)) &&
        (!term || row.description.toLowerCase().includes(term) || row.category.toLowerCase().includes(term)),
    )
  }, [rows, search, month])

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" role="dialog" aria-modal aria-label="הקובץ שהועלה">
      <div className="flex max-h-full w-full max-w-5xl flex-col rounded-2xl bg-white shadow-xl">
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3">
          <div className="min-w-0">
            <h2 className="font-semibold text-slate-900">הקובץ שהועלה</h2>
            <p className="truncate text-xs text-slate-500">{filename}: השורות כפי שהסוכן רואה אותן, אחרי ניקוי ונרמול</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded-lg border border-slate-300 px-4 py-1.5 text-sm text-slate-700 hover:bg-slate-50"
          >
            סגירה
          </button>
        </div>

        <div className="flex flex-wrap gap-2 border-b border-slate-200 px-5 py-3">
          <label htmlFor="file-search" className="sr-only">
            חיפוש
          </label>
          <input
            id="file-search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="חיפוש לפי תיאור או קטגוריה"
            className="min-w-48 flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100"
          />
          <label htmlFor="file-month" className="sr-only">
            חודש
          </label>
          <select
            id="file-month"
            value={month}
            onChange={(event) => setMonth(event.target.value)}
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          >
            <option value="">כל החודשים</option>
            {months.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          {rows && (
            <span className="self-center text-xs text-slate-500">
              מוצגות {shown.length} מתוך {rows.length} שורות
            </span>
          )}
        </div>

        <div className="overflow-auto">
          {error && <p className="p-5 text-sm text-red-700">{error}</p>}
          {!rows && !error && <p className="p-8 text-center text-slate-500">טוען...</p>}
          {rows && (
            <table className="w-full border-collapse text-sm">
              <thead className="sticky top-0 bg-slate-100 text-xs text-slate-600">
                <tr>
                  <th className="hidden px-3 py-2 text-start font-medium sm:table-cell">#</th>
                  <th className="px-3 py-2 text-start font-medium">תאריך</th>
                  <th className="px-3 py-2 text-start font-medium">תיאור</th>
                  <th className="px-3 py-2 text-start font-medium">קטגוריה</th>
                  <th className="px-3 py-2 text-end font-medium">סכום (₪)</th>
                  <th className="hidden px-3 py-2 text-start font-medium md:table-cell">הערה</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((row) => {
                  const excluded = row.flags.includes('transfer') || row.flags.includes('foreign_currency')
                  const income = row.kind === 'income'
                  const refund = row.flags.includes('refund')
                  return (
                    <tr key={row.id} className={`border-t border-slate-100 ${excluded ? 'text-slate-400' : ''}`}>
                      <td className="hidden px-3 py-1.5 text-slate-400 sm:table-cell">{row.id}</td>
                      <td className="whitespace-nowrap px-3 py-1.5" dir="ltr">
                        {row.date}
                      </td>
                      <td className="px-3 py-1.5">{row.description}</td>
                      <td className="px-3 py-1.5">{row.category}</td>
                      <td
                        className={`whitespace-nowrap px-3 py-1.5 text-end font-medium tabular-nums ${
                          excluded ? '' : income || refund ? 'text-emerald-700' : 'text-slate-800'
                        }`}
                        dir="ltr"
                      >
                        {income || refund ? '+' : '-'}
                        {shekels(Number(row.amount))}
                      </td>
                      <td className="hidden px-3 py-1.5 text-xs text-slate-500 md:table-cell">
                        {row.flags.map((flag) => FLAG_LABELS[flag] ?? flag).join(', ') || (income ? 'הכנסה' : '')}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
          {rows && shown.length === 0 && <p className="p-8 text-center text-slate-500">אין שורות שמתאימות לסינון.</p>}
        </div>
      </div>
    </div>
  )
}
