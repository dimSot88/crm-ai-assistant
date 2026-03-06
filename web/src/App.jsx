import { useState, useRef, useEffect } from 'react'
import ReactMarkdown from 'react-markdown'
import './App.css'

const API_BASE = '/api'

const INITIAL_MESSAGE = {
  role: 'assistant',
  content: "Hi! I'm your CRM data analyst. I can build targeting lists, inspect distinct values for filters, and run analyses. Describe what you need (e.g. active White Caviar clients, distinct product groups, or a targeting list with SFCC ID for export).",
}

function App() {
  const [messages, setMessages] = useState([INITIAL_MESSAGE])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [provider, setProvider] = useState('openai')
  const [model, setModel] = useState('')
  const [useRouter, setUseRouter] = useState(false)
  const [lastQueryResult, setLastQueryResult] = useState(null)
  const [expandedSteps, setExpandedSteps] = useState(false)
  const [expandedBenchmark, setExpandedBenchmark] = useState(false)
  const [expandedSql, setExpandedSql] = useState(false)
  const messagesEndRef = useRef(null)
  const inputRef = useRef(null)

  const scrollToBottom = () => messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  useEffect(scrollToBottom, [messages])

  const analyze = async (text) => {
    setLoading(true)
    setError(null)
    setLastQueryResult(null)
    const userMsg = { role: 'user', content: text }
    setMessages((m) => [...m, userMsg])

    const history = messages
      .filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({ role: m.role, content: m.content }))
    history.push(userMsg)

    try {
      const res = await fetch(`${API_BASE}/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: text.trim(),
          provider: provider || undefined,
          model: model || undefined,
          benchmark: true,
          conversation_history: history.slice(0, -1),
          use_router: useRouter,
        }),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || res.statusText)

      setLastQueryResult(data.query_result || null)
      setMessages((m) => [
        ...m,
        { role: 'assistant', content: data.response, _steps: data.steps, _query: data.query, _benchmark: data.benchmark },
      ])
    } catch (err) {
      setError(err.message)
      setMessages((m) => [...m, { role: 'assistant', content: `Error: ${err.message}` }])
    } finally {
      setLoading(false)
      setInput('')
      inputRef.current?.focus()
    }
  }

  const handleSubmit = (e) => {
    e.preventDefault()
    const t = input.trim()
    if (!t || loading) return
    analyze(t)
  }

  const downloadCsv = () => {
    if (!lastQueryResult?.csv) return
    const blob = new Blob([lastQueryResult.csv], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'query_result.csv'
    a.click()
    URL.revokeObjectURL(url)
  }

  const downloadXlsx = () => {
    if (!lastQueryResult?.columns || !lastQueryResult?.rows) return
    const XLSX = window.XLSX
    if (!XLSX) {
      alert('XLSX export requires the xlsx library. Use CSV for now.')
      return
    }
    const ws = XLSX.utils.aoa_to_sheet([lastQueryResult.columns, ...lastQueryResult.rows])
    const wb = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(wb, ws, 'Results')
    XLSX.writeFile(wb, 'query_result.xlsx')
  }

  const lastAssistant = messages.filter((m) => m.role === 'assistant').pop()
  const steps = lastAssistant?._steps || []
  const benchmark = lastAssistant?._benchmark
  const extractedSql = lastAssistant?._query

  const cleanSteps = steps
    .filter((s) => s.role === 'tool' && s.name && !(s.summary || '').toLowerCase().startsWith('error:'))
    .map((s) => ({
      name: s.name,
      label: { get_schema: 'Loaded schema', get_distinct_values: 'Validated filter values', execute_read_only_query: 'Executed analysis query', execute_final_query: 'Executed final query' }[s.name] || s.name,
      preview: (s.summary || '').slice(0, 220),
    }))

  return (
    <div className="app">
      <header className="header">
        <div className="header-inner">
          <h1 className="logo">LA PRAIRIE</h1>
          <span className="tagline">CRM AI Analyst</span>
        </div>
      </header>

      <aside className="sidebar">
        <div className="sidebar-section">
          <h3>Preferences</h3>
          <label>
            <span>LLM Provider</span>
            <select value={provider} onChange={(e) => setProvider(e.target.value)}>
              <option value="openai">OpenAI</option>
              <option value="ollama">Ollama</option>
            </select>
          </label>
          <label>
            <span>Model</span>
            <input
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder={provider === 'openai' ? 'gpt-4o-mini' : 'qwen2.5-coder:7b'}
            />
          </label>
          <label className="checkbox-label">
            <input type="checkbox" checked={useRouter} onChange={(e) => setUseRouter(e.target.checked)} />
            Use router (intent)
          </label>
        </div>
      </aside>

      <main className="main">
        <div className="chat-container">
          <div className="messages">
            {messages.map((msg, i) => (
              <div key={i} className={`message message-${msg.role}`}>
                <div className="message-avatar">{msg.role === 'user' ? 'You' : 'AI'}</div>
                <div className="message-content">
                  {msg.role === 'system' ? null : (
                    <div className="message-text">
                      <ReactMarkdown>{msg.content}</ReactMarkdown>
                    </div>
                  )}
                  {msg.role === 'assistant' && i === messages.length - 1 && (
                    <>
                      {cleanSteps.length > 0 && (
                        <div className="expandable">
                          <button type="button" className="expand-trigger" onClick={() => setExpandedSteps((x) => !x)}>
                            Steps followed
                          </button>
                          {expandedSteps && (
                            <ul className="steps-list">
                              {cleanSteps.map((s, j) => (
                                <li key={j}>{s.label}</li>
                              ))}
                            </ul>
                          )}
                        </div>
                      )}
                      {extractedSql && (
                        <div className="expandable">
                          <button type="button" className="expand-trigger" onClick={() => setExpandedSql((x) => !x)}>
                            SQL
                          </button>
                          {expandedSql && (
                            <pre className="sql-block">
                              <code>{extractedSql}</code>
                            </pre>
                          )}
                        </div>
                      )}
                      {lastQueryResult?.sql && (
                        <div className="expandable">
                          <button type="button" className="expand-trigger" onClick={() => setExpandedSql((x) => !x)}>
                            Executed SQL
                          </button>
                          {expandedSql && (
                            <pre className="sql-block">
                              <code>{lastQueryResult.sql}</code>
                            </pre>
                          )}
                        </div>
                      )}
                      {lastQueryResult && (
                        <div className="downloads">
                          <button type="button" className="btn-download" onClick={downloadCsv} disabled={!lastQueryResult?.csv}>
                            Download CSV
                          </button>
                          <button type="button" className="btn-download" onClick={downloadXlsx} disabled={!lastQueryResult?.columns?.length}>
                            Download XLSX
                          </button>
                        </div>
                      )}
                      {benchmark && (
                        <div className="expandable">
                          <button type="button" className="expand-trigger" onClick={() => setExpandedBenchmark((x) => !x)}>
                            Benchmark
                          </button>
                          {expandedBenchmark && (
                            <pre className="benchmark-block">
                              {JSON.stringify(
                                {
                                  provider: benchmark.provider,
                                  model: benchmark.model,
                                  runtime_seconds: benchmark.runtime_seconds,
                                  tool_call_count: benchmark.tool_call_count,
                                  status: benchmark.status,
                                },
                                null,
                                2
                              )}
                            </pre>
                          )}
                        </div>
                      )}
                    </>
                  )}
                </div>
              </div>
            ))}
            {loading && (
              <div className="message message-assistant">
                <div className="message-avatar">AI</div>
                <div className="message-content">
                  <div className="typing">Working on your request…</div>
                </div>
              </div>
            )}
            <div ref={messagesEndRef} />
          </div>

          {error && (
            <div className="error-banner">
              {error}
            </div>
          )}

          <form className="input-form" onSubmit={handleSubmit}>
            <input
              ref={inputRef}
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Describe your target list or ask a question..."
              disabled={loading}
              className="chat-input"
            />
            <button type="submit" disabled={loading || !input.trim()} className="btn-send">
              Send
            </button>
          </form>
        </div>
      </main>
    </div>
  )
}

export default App
