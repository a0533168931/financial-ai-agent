import { useCallback, useState } from 'react'
import { api, type DatasetInfo } from './api'
import { Chat, type ChatMessage } from './components/Chat'
import { DataPanel } from './components/DataPanel'
import { FileView } from './components/FileView'
import { ReportView } from './components/ReportView'
import { Welcome } from './components/Welcome'

interface ReportState {
  loading: boolean
  report: string | null
  message: string | null
}

export default function App() {
  const [data, setData] = useState<DatasetInfo | null>(null)
  const [loadingFile, setLoadingFile] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [thinking, setThinking] = useState(false)
  const [report, setReport] = useState<ReportState | null>(null)
  const [viewingFile, setViewingFile] = useState(false)

  async function open(load: () => Promise<DatasetInfo>) {
    setLoadingFile(true)
    setLoadError(null)
    try {
      setData(await load())
      setMessages([])
    } catch (error) {
      setLoadError((error as Error).message)
    } finally {
      setLoadingFile(false)
    }
  }

  async function send(text: string) {
    if (!data) return
    setMessages((current) => [...current, { role: 'user', text }])
    setThinking(true)
    try {
      const reply = await api.chat(data.session_id, text)
      setMessages((current) => [
        ...current,
        { role: 'assistant', text: reply.answer, warnings: reply.warnings, tools: reply.tools },
      ])
    } catch (error) {
      setMessages((current) => [...current, { role: 'error', text: (error as Error).message }])
    } finally {
      setThinking(false)
    }
  }

  async function newChat() {
    if (!data) return
    try {
      await api.reset(data.session_id)
      setMessages([])
    } catch (error) {
      setMessages((current) => [...current, { role: 'error', text: (error as Error).message }])
    }
  }

  async function makeReport() {
    if (!data) return
    setReport({ loading: true, report: null, message: null })
    try {
      const result = await api.report(data.session_id)
      setReport({ loading: false, report: result.report, message: result.message })
    } catch (error) {
      setReport({ loading: false, report: null, message: (error as Error).message })
    }
  }

  const closeReport = useCallback(() => setReport(null), [])
  const closeFile = useCallback(() => setViewingFile(false), [])

  return (
    <div className="flex h-full flex-col">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-600 text-lg font-bold text-white" aria-hidden>
              ₪
            </div>
            <div>
              <p className="whitespace-nowrap font-bold leading-tight text-slate-900">יועץ פיננסי AI</p>
              <p className="hidden text-xs text-slate-500 sm:block">ניתוח הכנסות והוצאות בעברית</p>
            </div>
          </div>
          <span className="shrink-0 whitespace-nowrap rounded-full bg-amber-100 px-3 py-1 text-xs font-medium text-amber-800">
            נתוני דמה בלבד
          </span>
        </div>
      </header>

      <main className="min-h-0 flex-1">
        {!data ? (
          <div className="h-full overflow-y-auto">
            <Welcome busy={loadingFile} error={loadError} onFile={(file) => open(() => api.upload(file))} onSample={() => open(api.sample)} />
          </div>
        ) : (
          <div className="mx-auto flex h-full max-w-6xl flex-col gap-4 p-4 lg:flex-row">
            <DataPanel
              data={data}
              busy={thinking || Boolean(report?.loading)}
              onReport={makeReport}
              onViewFile={() => setViewingFile(true)}
              onNewChat={newChat}
              onChangeFile={() => {
                setData(null)
                setMessages([])
              }}
            />
            <Chat messages={messages} thinking={thinking} onSend={send} />
          </div>
        )}
      </main>

      {report && <ReportView {...report} onClose={closeReport} />}
      {viewingFile && data && (
        <FileView sessionId={data.session_id} filename={data.filename} months={data.months} onClose={closeFile} />
      )}
    </div>
  )
}
