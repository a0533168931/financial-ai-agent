import type { DatasetInfo } from '../api'

interface Props {
  data: DatasetInfo
  busy: boolean
  onReport: () => void
  onViewFile: () => void
  onNewChat: () => void
  onChangeFile: () => void
}

export function DataPanel({ data, busy, onReport, onViewFile, onNewChat, onChangeFile }: Props) {
  return (
    <aside className="flex flex-col gap-4 lg:w-80 lg:shrink-0">
      <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <p className="text-xs font-medium text-slate-500">הקובץ שנטען</p>
        <p className="mt-1 truncate font-semibold text-slate-900" title={data.filename}>
          {data.filename}
        </p>

        <dl className="mt-4 grid grid-cols-2 gap-3 text-sm">
          <Stat label="עסקאות" value={data.rows_loaded.toLocaleString('he-IL')} />
          <Stat label="חודשים" value={String(data.months.length)} />
          <Stat label="קטגוריות" value={String(data.categories.length)} />
          <Stat label="העברות שהוחרגו" value={String(data.excluded_transfers)} />
        </dl>

        {data.period && <p className="mt-4 text-sm text-slate-600">תקופה: {data.period}</p>}
        <div className="mt-2 flex flex-wrap gap-1.5">
          {data.months.map((month) => {
            const partial = data.last_month_partial && month === data.last_month
            return (
              <span
                key={month}
                className={`rounded-md px-2 py-0.5 text-xs ${partial ? 'bg-amber-100 text-amber-800' : 'bg-slate-100 text-slate-700'}`}
              >
                {month}
                {partial && ' (חלקי)'}
              </span>
            )
          })}
        </div>

        {(data.warnings.length > 0 || data.rows_skipped > 0) && (
          <ul className="mt-4 space-y-1.5 text-xs text-amber-900">
            {data.rows_skipped > 0 && (
              <li className="rounded-md bg-amber-50 px-2 py-1.5">
                {data.rows_skipped} שורות דולגו:{' '}
                {Object.entries(data.skip_reasons)
                  .map(([reason, count]) => `${reason} (${count})`)
                  .join(', ')}
              </li>
            )}
            {data.warnings.map((warning) => (
              <li key={warning} className="rounded-md bg-amber-50 px-2 py-1.5">
                {warning}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="flex flex-col gap-2">
        <button
          type="button"
          onClick={onReport}
          disabled={busy}
          className="rounded-xl bg-slate-900 px-4 py-3 font-semibold text-white shadow-sm transition hover:bg-slate-800 disabled:opacity-50"
        >
          צרו דוח חודשי מלא
        </button>
        <button
          type="button"
          onClick={onViewFile}
          className="rounded-xl border border-emerald-600 bg-white px-4 py-2.5 font-semibold text-emerald-700 transition hover:bg-emerald-50"
        >
          צפייה בקובץ שהעליתי
        </button>
        <div className="grid grid-cols-2 gap-2">
          <button
            type="button"
            onClick={onNewChat}
            disabled={busy}
            className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
          >
            שיחה חדשה
          </button>
          <button
            type="button"
            onClick={onChangeFile}
            disabled={busy}
            className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
          >
            החלפת קובץ
          </button>
        </div>
      </div>

      <p className="text-xs leading-5 text-slate-500">
        הסוכן הוא כלי עזר לניתוח, ולא ייעוץ פיננסי מורשה. חריגה היא סימן סטטיסטי בלבד, ולא הוכחה לטעות או להונאה.
      </p>
    </aside>
  )
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg bg-slate-50 px-3 py-2">
      <dt className="text-xs text-slate-500">{label}</dt>
      <dd className="text-lg font-semibold text-slate-900">{value}</dd>
    </div>
  )
}
