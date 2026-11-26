import { useRef, useState } from 'react'

interface Props {
  busy: boolean
  error: string | null
  onFile: (file: File) => void
  onSample: () => void
}

export function Welcome({ busy, error, onFile, onSample }: Props) {
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)

  function pick(files: FileList | null) {
    const file = files?.[0]
    if (file) onFile(file)
  }

  return (
    <div className="mx-auto max-w-2xl px-4 py-10">
      <div className="text-center">
        <h1 className="text-3xl font-bold text-slate-900 sm:text-4xl">להבין לאן הולך הכסף</h1>
        <p className="mt-3 text-lg text-slate-600">
          מעלים קובץ הכנסות והוצאות, ושואלים בעברית. הסוכן מחשב כל מספר מתוך הנתונים, ולא ממציא.
        </p>
      </div>

      <div className="mt-6 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900" role="note">
        <strong className="font-semibold">גרסת הדגמה:</strong> השאלות והנתונים נשלחים לשירות AI חיצוני (Google Gemini,
        שכבה חינמית) שעשוי להשתמש בהם. <strong className="font-semibold">אין להעלות נתונים אמיתיים</strong>, רק קובצי
        דמה.
      </div>

      <button
        type="button"
        disabled={busy}
        onClick={() => input.current?.click()}
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          pick(event.dataTransfer.files)
        }}
        className={`mt-6 flex w-full flex-col items-center gap-2 rounded-2xl border-2 border-dashed px-6 py-10 transition
          ${dragging ? 'border-emerald-500 bg-emerald-50' : 'border-slate-300 bg-white hover:border-emerald-400 hover:bg-emerald-50/40'}
          disabled:cursor-wait disabled:opacity-60`}
      >
        <svg aria-hidden className="h-10 w-10 text-emerald-600" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={1.6}>
          <path strokeLinecap="round" strokeLinejoin="round" d="M12 16V4m0 0-4 4m4-4 4 4M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
        </svg>
        <span className="text-lg font-semibold text-slate-800">{busy ? 'טוען את הקובץ...' : 'גררו לכאן קובץ CSV או לחצו לבחירה'}</span>
        <span className="text-sm text-slate-500">עד 2MB. עמודות בעברית או באנגלית</span>
      </button>
      <input
        ref={input}
        type="file"
        accept=".csv,text/csv"
        className="hidden"
        onChange={(event) => {
          pick(event.target.files)
          event.target.value = ''
        }}
      />

      <div className="mt-4 flex items-center justify-center gap-3 text-sm text-slate-500">
        <span className="h-px w-12 bg-slate-200" />
        או
        <span className="h-px w-12 bg-slate-200" />
      </div>
      <div className="mt-4 text-center">
        <button
          type="button"
          disabled={busy}
          onClick={onSample}
          className="rounded-xl bg-emerald-600 px-6 py-3 font-semibold text-white shadow-sm transition hover:bg-emerald-700 disabled:opacity-60"
        >
          נסו עם קובץ דוגמה
        </button>
      </div>

      {error && (
        <div className="mt-6 whitespace-pre-line rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800" role="alert">
          {error}
        </div>
      )}

      <details className="mt-8 rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-600">
        <summary className="cursor-pointer font-semibold text-slate-800">איזה קובץ אפשר להעלות?</summary>
        <ul className="mt-3 list-disc space-y-1 ps-5">
          <li>
            עמודות חובה: <b>תאריך</b> (date), <b>תיאור</b> (description / פרטים), ו<b>סכום</b> (amount), או עמודות{' '}
            <b>חובה</b> ו<b>זכות</b>.
          </li>
          <li>עמודות רשות: קטגוריה (category), סוג (kind: income / expense), מטבע (currency).</li>
          <li>תאריכים בפורמט 2026-10-31 או 31/10/2026. סכום שלילי הוא הוצאה.</li>
          <li>העברות בין חשבונות ותשלומי כרטיס אשראי לא נספרים בסיכומים.</li>
        </ul>
      </details>
    </div>
  )
}
