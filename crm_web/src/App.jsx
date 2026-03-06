import { useMemo, useState } from 'react'
import './App.css'

const defaultAssistantMessage = {
  role: 'assistant',
  content:
    "Welcome to La Prairie CRM Analyst. Share your audience objective and I will help produce SQL-backed insights or export-ready targeting guidance.",
}

function ChatBubble({ role, content }) {
  return (
    <article className={`chat-bubble ${role === 'user' ? 'is-user' : 'is-assistant'}`}>
      <p>{content}</p>
    </article>
  )
}

function App() {
  const [messages, setMessages] = useState([defaultAssistantMessage])
  const [prompt, setPrompt] = useState('')
  const [isLoading, setIsLoading] = useState(false)
  const [provider, setProvider] = useState('openai')
  const [model, setModel] = useState('gpt-4o-mini')
  const [apiBaseUrl, setApiBaseUrl] = useState('http://127.0.0.1:8000')
  const [lastMeta, setLastMeta] = useState(null)
  const [lastError, setLastError] = useState('')

  const canSubmit = useMemo(() => prompt.trim().length > 0 && !isLoading, [prompt, isLoading])

  const sendPrompt = async (event) => {
    event.preventDefault()
    if (!canSubmit) return

    const userMessage = { role: 'user', content: prompt.trim() }
    setMessages((prev) => [...prev, userMessage])
    setPrompt('')
    setIsLoading(true)
    setLastMeta(null)
    setLastError('')

    try {
      const response = await fetch(`${apiBaseUrl.replace(/\/$/, '')}/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          text: userMessage.content,
          provider,
          model,
          benchmark: true,
        }),
      })

      const payload = await response.json()
      if (!response.ok) {
        const detail = payload?.detail || 'Unexpected API failure.'
        throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
      }

      setMessages((prev) => [...prev, { role: 'assistant', content: payload.response || 'No response.' }])
      setLastMeta({
        query: payload.query || '',
        steps: payload.steps || [],
        benchmark: payload.benchmark || null,
        validation: payload.validation || null,
      })
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Unexpected error'
      setLastError(message)
      setMessages((prev) => [
        ...prev,
        { role: 'assistant', content: 'I could not process that request. Please verify the API is running and try again.' },
      ])
    } finally {
      setIsLoading(false)
    }
  }

  return (
    <main className="site-shell">
      <header className="hero">
        <div>
          <p className="eyebrow">La Prairie CRM</p>
          <h1>Luxury analytics interface, built for campaign precision.</h1>
          <p className="hero-copy">
            A modern React experience inspired by the official La Prairie visual language. Ask for audience design, SQL analysis,
            and export guidance in one place.
          </p>
        </div>
      </header>

      <section className="control-panel">
        <label>
          API Base URL
          <input value={apiBaseUrl} onChange={(e) => setApiBaseUrl(e.target.value)} placeholder="http://127.0.0.1:8000" />
        </label>
        <label>
          Provider
          <select
            value={provider}
            onChange={(e) => {
              const selected = e.target.value
              setProvider(selected)
              setModel(selected === 'openai' ? 'gpt-4o-mini' : 'qwen2.5-coder:7b')
            }}
          >
            <option value="openai">OpenAI</option>
            <option value="ollama">Ollama</option>
          </select>
        </label>
        <label>
          Model
          <input value={model} onChange={(e) => setModel(e.target.value)} />
        </label>
      </section>

      <section className="content-grid">
        <section className="chat-panel">
          <div className="chat-header">
            <h2>CRM Analyst Conversation</h2>
            <p>Target lists, product filtering, SQL validation, and analyst summaries.</p>
          </div>

          <div className="chat-log">
            {messages.map((message, index) => (
              <ChatBubble key={`${message.role}-${index}`} role={message.role} content={message.content} />
            ))}
          </div>

          <form className="chat-form" onSubmit={sendPrompt}>
            <textarea
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="Example: Active Skin Caviar clients in 2025 YTD with export-ready profile columns."
            />
            <button type="submit" disabled={!canSubmit}>
              {isLoading ? 'Working...' : 'Analyze'}
            </button>
          </form>
          {lastError ? <p className="error-line">{lastError}</p> : null}
        </section>

        <aside className="insight-panel">
          <h3>Session Details</h3>
          <p className="card-copy">Review generated SQL, tool steps, and validator feedback after each response.</p>

          <div className="meta-block">
            <h4>Executed SQL</h4>
            <pre>{lastMeta?.query || 'No SQL captured yet.'}</pre>
          </div>

          <div className="meta-block">
            <h4>Tool Steps</h4>
            <ul>
              {(lastMeta?.steps || []).slice(0, 8).map((step, idx) => (
                <li key={`${step.name || 'step'}-${idx}`}>
                  {(step.name || 'tool').toUpperCase()}: {step.summary || 'No summary'}
                </li>
              ))}
              {(!lastMeta?.steps || lastMeta.steps.length === 0) && <li>No tool calls yet.</li>}
            </ul>
          </div>

          <div className="meta-block">
            <h4>Validation</h4>
            <p>Status: {lastMeta?.validation?.passed ? 'Passed' : 'Pending'}</p>
            <p>Action: {lastMeta?.validation?.action || 'n/a'}</p>
          </div>
        </aside>
      </section>
    </main>
  )
}

export default App
