import { useEffect } from 'react'
import { Markdown } from './Markdown'

interface Props {
  loading: boolean
  report: string | null
  message: string | null
  onClose: () => void
}

export function ReportView({ loading, report, message, onClose }: Props) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && !loading && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [loading, onClose])

  function download() {
    if (!report) return
    const blob = new Blob([report], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `report-${new Date().toISOString().slice(0, 10)}.md`
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" role="dialog" aria-modal aria-label="דוח פיננסי">
      <div className="flex max-h-full w-full max-w-3xl flex-col rounded-2xl bg-white shadow-xl">
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 px-5 py-3">
          <h2 className="font-semibold text-slate-900">דוח פיננסי</h2>
          <div className="flex gap-2">
            {report && (
              <button
                type="button"
                onClick={download}
                className="rounded-lg bg-emerald-600 px-4 py-1.5 text-sm font-semibold text-white hover:bg-emerald-700"
              >
                הורדה
              </button>
            )}
            <button
              type="button"
              onClick={onClose}
              disabled={loading}
              className="rounded-lg border border-slate-300 px-4 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              סגירה
            </button>
          </div>
        </div>
        <div className="overflow-y-auto px-6 py-5">
          {loading && (
            <div className="py-16 text-center text-slate-600">
              <div className="mx-auto mb-4 h-10 w-10 animate-spin rounded-full border-4 border-emerald-200 border-t-emerald-600" />
              הסוכן מנתח את הנתונים וכותב את הדוח. זה יכול לקחת עד דקה וחצי...
            </div>
          )}
          {!loading && report && <Markdown text={report} />}
          {!loading && !report && (
            <div className="whitespace-pre-line rounded-xl border border-amber-200 bg-amber-50 p-4 text-amber-900">
              לא הצלחתי לכתוב דוח מלא.
              {message && <p className="mt-2">{message}</p>}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
