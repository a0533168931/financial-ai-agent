import ReactMarkdown, { type Components } from 'react-markdown'

// Tailwind styles for the Markdown the agent writes (headings, lists, bold, tables).
const components: Components = {
  h1: ({ children }) => <h1 className="mb-4 text-2xl font-bold text-slate-900">{children}</h1>,
  h2: ({ children }) => (
    <h2 className="mt-6 mb-2 border-b border-slate-200 pb-1 text-lg font-semibold text-slate-900">{children}</h2>
  ),
  h3: ({ children }) => <h3 className="mt-4 mb-2 font-semibold text-slate-900">{children}</h3>,
  p: ({ children }) => <p className="my-2 leading-7">{children}</p>,
  ul: ({ children }) => <ul className="my-2 list-disc space-y-1 ps-5">{children}</ul>,
  ol: ({ children }) => <ol className="my-2 list-decimal space-y-1 ps-5">{children}</ol>,
  li: ({ children }) => <li className="leading-7">{children}</li>,
  strong: ({ children }) => <strong className="font-semibold text-slate-900">{children}</strong>,
  hr: () => <hr className="my-4 border-slate-200" />,
  blockquote: ({ children }) => (
    <blockquote className="my-3 rounded-lg border-s-4 border-amber-400 bg-amber-50 px-3 py-2 text-amber-900">
      {children}
    </blockquote>
  ),
  table: ({ children }) => (
    <div className="my-3 overflow-x-auto">
      <table className="w-full border-collapse text-sm">{children}</table>
    </div>
  ),
  th: ({ children }) => <th className="border border-slate-200 bg-slate-100 px-2 py-1 text-start">{children}</th>,
  td: ({ children }) => <td className="border border-slate-200 px-2 py-1">{children}</td>,
}

export function Markdown({ text }: { text: string }) {
  // Links are not rendered as links: answers are built from user data, never trusted HTML.
  return (
    <div className="text-[15px] text-slate-700">
      <ReactMarkdown components={components} skipHtml disallowedElements={['a', 'img']} unwrapDisallowed>
        {text}
      </ReactMarkdown>
    </div>
  )
}
