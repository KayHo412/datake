import { useEffect, useRef, useState, type FormEvent } from 'react'
import {
  Activity,
  AlertCircle,
  BriefcaseBusiness,
  CheckCircle2,
  Download,
  FileSpreadsheet,
  LayoutDashboard,
  LoaderCircle,
  Plus,
  Search,
  Settings,
  Trash2,
  Upload,
  X,
} from 'lucide-react'

const API_BASE = import.meta.env.DEV ? '/api' : (import.meta.env.VITE_API_URL || '')

type DashboardRun = {
  source_path?: string
  status?: string
  rows_in?: number
  rows_out?: number
  rejected_rows?: number
  sensitive_columns?: Record<string, string[]>
  created_at?: string
}

type Dashboard = {
  total_runs: number
  successful_runs: number
  failed_runs: number
  recent_runs: DashboardRun[]
}

type JobListing = {
  listing_id: string
  title: string
  company: string
  location: string
  url: string
  remote: string
  salary: string
  posted_at: string
  status: 'new' | 'reviewed' | 'applied' | 'interview' | 'rejected' | string
  notes: string
  match_score?: number
  match_reasons?: string
}

type ManualJobForm = {
  title: string
  company: string
  location: string
  url: string
  posted_at: string
  salary: string
  remote: string
  description: string
  notes: string
}

const EMPTY_MANUAL_JOB: ManualJobForm = {
  title: '',
  company: '',
  location: '',
  url: '',
  posted_at: '',
  salary: '',
  remote: '',
  description: '',
  notes: '',
}

type JobPreferences = {
  titles: string[]
  title_match_mode: 'exact' | 'similar'
  locations: string[]
  skills: string[]
  keywords: string[]
  remote_only: boolean
  sources: string[]
  minimum_score: number
}

type CareerSourceResult = {
  title: string
  url: string
  snippet: string
  scraping_supported: boolean
}

type Job = {
  job_id: string
  file_id: string
  filename: string
  status: 'queued' | 'running' | 'completed' | 'failed' | string
  rows_in?: number
  rows_out?: number
  rejected_rows?: number
  report_available?: boolean
  error?: string
}

async function requestCareerSources(
  company: string,
  apiKey: string,
  signal?: AbortSignal,
): Promise<CareerSourceResult[]> {
  const requestHeaders: HeadersInit = {}
  if (apiKey) requestHeaders['X-API-Key'] = apiKey
  const response = await fetch(
    `${API_BASE}/jobs/sources/discover?company=${encodeURIComponent(company)}`,
    { headers: requestHeaders, signal },
  )
  const payload = await response.json()
  if (!response.ok) throw new Error(payload.detail || 'Unable to search careers pages')
  return payload.results || []
}

function App() {
  const [page, setPage] = useState<'dashboard' | 'files' | 'jobs' | 'settings'>('dashboard')
  const [dashboard, setDashboard] = useState<Dashboard | null>(null)
  const [dashboardError, setDashboardError] = useState('')
  const [apiKey, setApiKey] = useState(localStorage.getItem('datake_api_key') || '')
  const [health, setHealth] = useState<'checking' | 'online' | 'offline'>('checking')
  const [fileMessage, setFileMessage] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [uploading, setUploading] = useState(false)
  const [job, setJob] = useState<Job | null>(null)
  const [listings, setListings] = useState<JobListing[]>([])
  const [swipedListing, setSwipedListing] = useState({ id: '', offset: 0, dragging: false })
  const listingSwipeStart = useRef<{
    listingId: string
    x: number
    y: number
    offset: number
  } | null>(null)
  const [jobFilter, setJobFilter] = useState('all')
  const [jobFeed, setJobFeed] = useState<File | null>(null)
  const [jobsLoading, setJobsLoading] = useState(false)
  const [jobMessage, setJobMessage] = useState('')
  const [manualJobOpen, setManualJobOpen] = useState(false)
  const [manualJob, setManualJob] = useState<ManualJobForm>(EMPTY_MANUAL_JOB)
  const [manualJobSaving, setManualJobSaving] = useState(false)
  const [jobPreferences, setJobPreferences] = useState<JobPreferences>({
    titles: [],
    title_match_mode: 'similar',
    locations: [],
    skills: [],
    keywords: [],
    remote_only: false,
    sources: [],
    minimum_score: 0,
  })
  const [titleInput, setTitleInput] = useState('')
  const [locationInput, setLocationInput] = useState('')
  const [skillsInput, setSkillsInput] = useState('')
  const [keywordsInput, setKeywordsInput] = useState('')
  const [sourcesInput, setSourcesInput] = useState('')
  const [companySearch, setCompanySearch] = useState('')
  const [sourceResults, setSourceResults] = useState<CareerSourceResult[]>([])
  const [sourceSearchLoading, setSourceSearchLoading] = useState(false)
  const [sourceSearchError, setSourceSearchError] = useState('')
  const [preferencesLoading, setPreferencesLoading] = useState(false)
  const [message, setMessage] = useState('')
  const fileInput = useRef<HTMLInputElement>(null)
  const sourceSearchController = useRef<AbortController | null>(null)

  const headers = (): HeadersInit => {
    const value: HeadersInit = {}
    if (apiKey) value['X-API-Key'] = apiKey
    return value
  }

  const loadDashboard = async () => {
    setDashboardError('')
    try {
      const response = await fetch(`${API_BASE}/dashboard`, { headers: headers() })
      if (!response.ok) throw new Error(`Request failed (${response.status})`)
      setDashboard(await response.json())
    } catch (error) {
      setDashboardError(error instanceof Error ? error.message : 'Unable to load dashboard')
    }
  }

  const loadJobs = async (status = 'all') => {
    setJobsLoading(true)
    setJobMessage('')
    try {
      const query = status === 'all' ? '' : `?status=${encodeURIComponent(status)}`
      const response = await fetch(`${API_BASE}/jobs/listings${query}`, { headers: headers() })
      if (!response.ok) throw new Error(`Request failed (${response.status})`)
      const payload = await response.json()
      setListings(payload.listings || [])
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to load jobs')
    } finally {
      setJobsLoading(false)
    }
  }

  const loadJobPreferences = async () => {
    setPreferencesLoading(true)
    try {
      const response = await fetch(`${API_BASE}/jobs/preferences`, { headers: headers() })
      if (!response.ok) throw new Error(`Request failed (${response.status})`)
      const preferences: JobPreferences = await response.json()
      setJobPreferences(preferences)
      setTitleInput(preferences.titles.join(', '))
      setLocationInput(preferences.locations.join(', '))
      setSkillsInput(preferences.skills.join(', '))
      setKeywordsInput(preferences.keywords.join(', '))
      setSourcesInput(preferences.sources.join('\n'))
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Unable to load job preferences')
    } finally {
      setPreferencesLoading(false)
    }
  }

  const saveJobPreferences = async () => {
    setPreferencesLoading(true)
    setMessage('')
    try {
      const response = await fetch(`${API_BASE}/jobs/preferences`, {
        method: 'PUT',
        headers: { ...headers(), 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...jobPreferences,
          titles: titleInput.split(',').map(value => value.trim()).filter(Boolean),
          locations: locationInput.split(',').map(value => value.trim()).filter(Boolean),
          skills: skillsInput.split(',').map(value => value.trim()).filter(Boolean),
          keywords: keywordsInput.split(',').map(value => value.trim()).filter(Boolean),
          sources: sourcesInput.split('\n').map(value => value.trim()).filter(Boolean),
        }),
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Unable to save preferences')
      setJobPreferences(payload)
      setTitleInput(payload.titles.join(', '))
      setLocationInput(payload.locations.join(', '))
      setSkillsInput(payload.skills.join(', '))
      setKeywordsInput(payload.keywords.join(', '))
      setSourcesInput(payload.sources.join('\n'))
      setMessage(
        payload.cleared_listings
          ? `Job preferences saved; removed ${payload.cleared_listings} past listing(s) because no sources are configured`
          : 'Job preferences saved',
      )
      await loadJobs(jobFilter)
    } catch (error) {
      setMessage(error instanceof Error ? error.message : 'Unable to save preferences')
    } finally {
      setPreferencesLoading(false)
    }
  }

  const discoverSources = async () => {
    const company = companySearch.trim()
    if (!company) {
      setSourceSearchError('Enter a company name first')
      return
    }
    sourceSearchController.current?.abort()
    const controller = new AbortController()
    sourceSearchController.current = controller
    setSourceSearchLoading(true)
    setSourceSearchError('')
    setSourceResults([])
    try {
      const results = await requestCareerSources(company, apiKey, controller.signal)
      setSourceResults(results)
      if (!results.length) setSourceSearchError('No career pages found')
    } catch (error) {
      if (!controller.signal.aborted) {
        setSourceSearchError(error instanceof Error ? error.message : 'Unable to search careers pages')
      }
    } finally {
      if (!controller.signal.aborted) setSourceSearchLoading(false)
    }
  }

  useEffect(() => {
    const company = companySearch.trim()
    sourceSearchController.current?.abort()
    setSourceSearchLoading(false)
    if (company.length < 2) {
      setSourceResults([])
      setSourceSearchError('')
      return
    }

    const controller = new AbortController()
    sourceSearchController.current = controller
    setSourceResults([])
    setSourceSearchError('')
    const timer = window.setTimeout(async () => {
      setSourceSearchLoading(true)
      try {
        const results = await requestCareerSources(company, apiKey, controller.signal)
        if (controller.signal.aborted) return
        setSourceResults(results)
        if (!results.length) setSourceSearchError('No career pages found')
      } catch (error) {
        if (!controller.signal.aborted) {
          setSourceSearchError(error instanceof Error ? error.message : 'Unable to search careers pages')
        }
      } finally {
        if (!controller.signal.aborted) setSourceSearchLoading(false)
      }
    }, 450)

    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [companySearch, apiKey])

  const addDiscoveredSource = (url: string) => {
    const current = sourcesInput.split('\n').map(value => value.trim()).filter(Boolean)
    if (!current.includes(url)) {
      setSourcesInput([...current, url].join('\n'))
    }
  }

  const importJobs = async () => {
    if (!jobFeed) return
    setJobsLoading(true)
    setJobMessage('')
    try {
      const form = new FormData()
      form.append('file', jobFeed)
      const importHeaders = apiKey ? { 'X-API-Key': apiKey } : undefined
      const response = await fetch(`${API_BASE}/jobs/listings/import`, {
        method: 'POST',
        headers: importHeaders,
        body: form,
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Import failed')
      setJobFeed(null)
      setJobMessage(`Imported ${payload.imported} new listing(s)`)
      await loadJobs(jobFilter)
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to import jobs')
    } finally {
      setJobsLoading(false)
    }
  }

  const scrapeJobs = async () => {
    setJobsLoading(true)
    setJobMessage('')
    try {
      const response = await fetch(`${API_BASE}/jobs/scrape`, {
        method: 'POST',
        headers: headers(),
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Scrape failed')
      setJobMessage(
        payload.cleared !== undefined
          ? `No job sources configured; removed ${payload.cleared} past listing(s)`
          : `Scraped ${payload.scraped} listing(s); imported ${payload.imported} new listing(s)`,
      )
      await loadJobs(jobFilter)
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to scrape jobs')
    } finally {
      setJobsLoading(false)
    }
  }

  const addManualJob = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setManualJobSaving(true)
    setJobMessage('')
    try {
      const response = await fetch(`${API_BASE}/jobs/listings`, {
        method: 'POST',
        headers: { ...headers(), 'Content-Type': 'application/json' },
        body: JSON.stringify(manualJob),
      })
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Unable to add job listing')
      setManualJob(EMPTY_MANUAL_JOB)
      setManualJobOpen(false)
      setJobMessage(payload.inserted ? 'Job added to your list' : 'This job is already in your list')
      await loadJobs(jobFilter)
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to add job listing')
    } finally {
      setManualJobSaving(false)
    }
  }

  const updateListing = async (listingId: string, status: string, notes: string) => {
    try {
      const response = await fetch(`${API_BASE}/jobs/listings/${listingId}`, {
        method: 'PATCH',
        headers: { ...headers(), 'Content-Type': 'application/json' },
        body: JSON.stringify({ status, notes }),
      })
      if (!response.ok) throw new Error('Unable to update listing')
      await loadJobs(jobFilter)
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to update listing')
    }
  }

  const removeListing = async (listingId: string) => {
    const listing = listings.find(item => item.listing_id === listingId)
    if (!listing) return

    setJobsLoading(true)
    setJobMessage('')
    try {
      const response = await fetch(
        `${API_BASE}/jobs/listings/${encodeURIComponent(listingId)}`,
        { method: 'DELETE', headers: headers() },
      )
      const payload = await response.json()
      if (!response.ok) throw new Error(payload.detail || 'Unable to remove listing')
      await loadJobs(jobFilter)
      setJobMessage(`Removed "${listing.title}" from your list`)
    } catch (error) {
      setJobMessage(error instanceof Error ? error.message : 'Unable to remove listing')
    } finally {
      setJobsLoading(false)
    }
  }

  const exportJobs = async () => {
    const response = await fetch(`${API_BASE}/jobs/listings/export`, {
      method: 'POST',
      headers: headers(),
    })
    if (!response.ok) {
      setJobMessage('Unable to export the checklist')
      return
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'job_checklist.xlsx'
    link.click()
    URL.revokeObjectURL(url)
  }

  useEffect(() => {
    const checkHealth = async () => {
      try {
        const response = await fetch(`${API_BASE}/health`)
        setHealth(response.ok ? 'online' : 'offline')
      } catch {
        setHealth('offline')
      }
    }
    checkHealth()
    loadDashboard()
    loadJobs('all')
    loadJobPreferences()
  }, [])

  useEffect(() => {
    if (!job || !['queued', 'running'].includes(job.status)) return
    const timer = window.setInterval(async () => {
      try {
        const response = await fetch(`${API_BASE}/jobs/${job.job_id}`, { headers: headers() })
        if (response.ok) setJob(await response.json())
      } catch {
        // Keep the last known status while polling.
      }
    }, 1500)
    return () => window.clearInterval(timer)
  }, [job?.job_id, job?.status, apiKey])

  const saveApiKey = () => {
    localStorage.setItem('datake_api_key', apiKey)
    setMessage('API key saved')
    loadDashboard()
  }

  const uploadAndProcess = async () => {
    if (!file) return
    setUploading(true)
    setFileMessage('')
    setJob(null)
    try {
      const form = new FormData()
      form.append('file', file)
      const uploadHeaders = apiKey ? { 'X-API-Key': apiKey } : undefined
      const upload = await fetch(`${API_BASE}/files`, {
        method: 'POST',
        headers: uploadHeaders,
        body: form,
      })
      if (!upload.ok) throw new Error((await upload.json()).detail || 'Upload failed')
      const uploaded = await upload.json()

      const process = await fetch(`${API_BASE}/files/${uploaded.file_id}/process`, {
        method: 'POST',
        headers: headers(),
      })
      if (!process.ok) throw new Error((await process.json()).detail || 'Processing failed')
      setJob(await process.json())
      setFile(null)
      if (fileInput.current) fileInput.current.value = ''
    } catch (error) {
      setFileMessage(error instanceof Error ? error.message : 'Unable to process file')
    } finally {
      setUploading(false)
    }
  }

  const download = async () => {
    if (!job) return
    const response = await fetch(`${API_BASE}/files/${job.file_id}/download`, { headers: headers() })
    if (!response.ok) {
      setFileMessage('The processed file is not available yet.')
      return
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = job.filename.replace(/\.[^.]+$/, '_cleaned.csv')
    link.click()
    URL.revokeObjectURL(url)
  }

  const openReport = async () => {
    if (!job) return
    const response = await fetch(`${API_BASE}/jobs/${job.job_id}/report`, { headers: headers() })
    if (!response.ok) {
      setFileMessage('The report is not available.')
      return
    }
    const report = await response.json()
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    window.open(url, '_blank', 'noopener,noreferrer')
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark">D</span><span>Datake</span></div>
        <nav>
          <button className={page === 'dashboard' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('dashboard')}>
            <LayoutDashboard size={18} /> Dashboard
          </button>
          <button className={page === 'files' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('files')}>
            <FileSpreadsheet size={18} /> Files
          </button>
          <button className={page === 'jobs' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('jobs')}>
            <BriefcaseBusiness size={18} /> Jobs
          </button>
          <button className={page === 'settings' ? 'nav-item active' : 'nav-item'} onClick={() => setPage('settings')}>
            <Settings size={18} /> Settings
          </button>
        </nav>
        <div className={`server-status ${health}`}>
          <span /> API {health}
        </div>
      </aside>

      <main>
        <header className="topbar">
          <div>
            <p className="eyebrow">Workspace</p>
            <h1>{page === 'dashboard' ? 'Dashboard' : page === 'files' ? 'File processing' : page === 'jobs' ? 'Job listings' : 'Settings'}</h1>
          </div>
          <button className="icon-button" aria-label="Search"><Search size={18} /></button>
        </header>

        <div className="content">
          {page === 'dashboard' && (
            <>
              <div className="metric-grid">
                <Metric label="Total runs" value={dashboard?.total_runs ?? '—'} icon={<Activity size={18} />} />
                <Metric label="Successful" value={dashboard?.successful_runs ?? '—'} icon={<CheckCircle2 size={18} />} />
                <Metric label="Failed" value={dashboard?.failed_runs ?? '—'} icon={<AlertCircle size={18} />} />
              </div>

              {dashboardError && <div className="notice error"><AlertCircle size={16} /> {dashboardError}</div>}

              <section className="panel">
                <div className="panel-header"><div><h2>Recent runs</h2><p>Latest processing activity</p></div></div>
                <div className="table-wrap">
                  <table>
                    <thead><tr><th>File</th><th>Status</th><th>Rows</th><th>Rejected</th><th>Completed</th></tr></thead>
                    <tbody>
                      {(dashboard?.recent_runs || []).map((run, index) => (
                        <tr key={`${run.source_path}-${index}`}>
                          <td>{run.source_path ? run.source_path.split('/').pop() : '—'}</td>
                          <td><span className={`status ${run.status}`}>{run.status || 'unknown'}</span></td>
                          <td>{run.rows_out ?? run.rows_in ?? '—'}</td>
                          <td>{run.rejected_rows ?? '—'}</td>
                          <td>{run.created_at ? new Date(run.created_at).toLocaleString() : '—'}</td>
                        </tr>
                      ))}
                      {!dashboard?.recent_runs?.length && (
                        <tr><td colSpan={5} className="empty">No processing runs yet</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            </>
          )}

          {page === 'files' && (
            <div className="file-layout">
              <section className="panel upload-panel">
                <div className="panel-header"><div><h2>Upload and process</h2><p>CSV, Excel, JSON, JSON Lines, or Parquet</p></div></div>
                <div
                  className={file ? 'dropzone selected' : 'dropzone'}
                  onClick={() => fileInput.current?.click()}
                  onDragOver={(event) => event.preventDefault()}
                  onDrop={(event) => {
                    event.preventDefault()
                    setFile(event.dataTransfer.files[0] || null)
                  }}
                >
                  <input
                    ref={fileInput}
                    type="file"
                    accept=".csv,.xlsx,.json,.jsonl,.parquet"
                    onChange={(event) => setFile(event.target.files?.[0] || null)}
                  />
                  {file ? <FileSpreadsheet size={28} /> : <Upload size={28} />}
                  <strong>{file ? file.name : 'Choose a file or drop it here'}</strong>
                  <span>{file ? `${(file.size / 1024).toFixed(1)} KB` : 'Maximum size 50 MB'}</span>
                </div>
                {file && <button className="text-button remove" onClick={() => setFile(null)}><X size={15} /> Remove file</button>}
                {fileMessage && <div className="notice error"><AlertCircle size={16} /> {fileMessage}</div>}
                <button className="primary-button" disabled={!file || uploading} onClick={uploadAndProcess}>
                  {uploading ? <LoaderCircle className="spin" size={17} /> : <Upload size={17} />}
                  {uploading ? 'Uploading' : 'Process file'}
                </button>
              </section>

              <section className="panel job-panel">
                <div className="panel-header"><div><h2>Processing status</h2><p>Latest file task</p></div></div>
                {!job ? (
                  <div className="empty-state"><FileSpreadsheet size={26} /><span>No file task yet</span></div>
                ) : (
                  <div className="job-status">
                    <div className="job-title"><strong>{job.filename}</strong><span className={`status ${job.status}`}>{job.status}</span></div>
                    {['queued', 'running'].includes(job.status) && <div className="progress"><span /></div>}
                    {job.status === 'failed' && <div className="notice error"><AlertCircle size={16} /> {job.error || 'Processing failed'}</div>}
                    {job.status === 'completed' && (
                      <>
                        <div className="job-metrics">
                          <div><span>Rows in</span><strong>{job.rows_in ?? '—'}</strong></div>
                          <div><span>Rows out</span><strong>{job.rows_out ?? '—'}</strong></div>
                          <div><span>Rejected</span><strong>{job.rejected_rows ?? '—'}</strong></div>
                        </div>
                        <div className="job-actions">
                          <button className="secondary-button" onClick={openReport}>View report</button>
                          <button className="primary-button" onClick={download}><Download size={16} /> Download</button>
                        </div>
                      </>
                    )}
                  </div>
                )}
              </section>
            </div>
          )}

          {page === 'jobs' && (
            <>
              <div className="jobs-toolbar">
                <div className="feed-import">
                  <input
                    type="file"
                    accept=".csv,.json,.jsonl"
                    onChange={(event) => setJobFeed(event.target.files?.[0] || null)}
                  />
                  <button className="primary-button" disabled={!jobFeed || jobsLoading} onClick={importJobs}>
                    <Upload size={16} /> Import feed
                  </button>
                </div>
                <button className="secondary-button" disabled={jobsLoading} onClick={scrapeJobs}>Scrape configured sources</button>
                <button
                  className="secondary-button"
                  disabled={jobsLoading}
                  onClick={() => {
                    setJobMessage('')
                    setManualJobOpen(!manualJobOpen)
                  }}
                >
                  <Plus size={16} /> Add job manually
                </button>
                <button className="secondary-button" onClick={exportJobs}><Download size={16} /> Export Excel</button>
              </div>

              {jobMessage && (
                <div className={jobMessage.includes('job added to your list') || jobMessage.includes('already in your list') ? 'notice success' : 'notice error'}>
                  <AlertCircle size={16} /> {jobMessage}
                </div>
              )}

              {manualJobOpen && (
                <form className="panel manual-job-form" onSubmit={addManualJob}>
                  <div className="panel-header">
                    <div><h2>Add a job manually</h2><p>Enter the details if the career page could not be scraped</p></div>
                  </div>
                  <div className="manual-job-grid">
                    <label>Job title<input required maxLength={300} value={manualJob.title} onChange={(event) => setManualJob({...manualJob, title: event.target.value})} /></label>
                    <label>Company<input required maxLength={200} value={manualJob.company} onChange={(event) => setManualJob({...manualJob, company: event.target.value})} /></label>
                    <label>Location<input maxLength={200} value={manualJob.location} onChange={(event) => setManualJob({...manualJob, location: event.target.value})} /></label>
                    <label>Job URL (optional)<input type="url" maxLength={2000} value={manualJob.url} onChange={(event) => setManualJob({...manualJob, url: event.target.value})} placeholder="https://…" /></label>
                    <label>Posted date<input type="date" value={manualJob.posted_at} onChange={(event) => setManualJob({...manualJob, posted_at: event.target.value})} /></label>
                    <label>Salary<input maxLength={200} value={manualJob.salary} onChange={(event) => setManualJob({...manualJob, salary: event.target.value})} /></label>
                    <label>Remote / workplace<input maxLength={100} value={manualJob.remote} onChange={(event) => setManualJob({...manualJob, remote: event.target.value})} placeholder="Remote, hybrid, onsite" /></label>
                    <label className="manual-job-wide">Description<textarea rows={3} maxLength={10000} value={manualJob.description} onChange={(event) => setManualJob({...manualJob, description: event.target.value})} /></label>
                    <label className="manual-job-wide">Notes<textarea rows={2} maxLength={5000} value={manualJob.notes} onChange={(event) => setManualJob({...manualJob, notes: event.target.value})} /></label>
                  </div>
                  <div className="manual-job-actions">
                    <button className="secondary-button" type="button" disabled={manualJobSaving} onClick={() => setManualJobOpen(false)}>Cancel</button>
                    <button className="primary-button" type="submit" disabled={manualJobSaving}>
                      {manualJobSaving ? <LoaderCircle className="spin" size={16} /> : <Plus size={16} />}
                      {manualJobSaving ? 'Adding…' : 'Add job'}
                    </button>
                  </div>
                </form>
              )}

              <div className="job-filter-row">
                <label htmlFor="job-status-filter">Status</label>
                <select
                  id="job-status-filter"
                  value={jobFilter}
                  onChange={(event) => {
                    setJobFilter(event.target.value)
                    loadJobs(event.target.value)
                  }}
                >
                  <option value="all">All listings</option>
                  <option value="new">New</option>
                  <option value="reviewed">Reviewed</option>
                  <option value="applied">Applied</option>
                  <option value="interview">Interview</option>
                  <option value="rejected">Rejected</option>
                </select>
              </div>

              <section className="panel">
                <div className="panel-header"><div><h2>Job listings</h2><p>{listings.length} listing(s) · Swipe right to reveal delete</p></div></div>
                {jobsLoading ? (
                  <div className="empty">Loading listings...</div>
                ) : listings.length ? (
                  <div className="job-list">
                    {listings.map((listing) => {
                      const offset = swipedListing.id === listing.listing_id ? swipedListing.offset : 0
                      return (
                        <div className="job-swipe-card" key={listing.listing_id}>
                          <button
                            className="job-swipe-delete"
                            type="button"
                            aria-label={`Remove ${listing.title} at ${listing.company}`}
                            onClick={() => void removeListing(listing.listing_id)}
                          >
                            <Trash2 size={20} />
                            <span>Delete</span>
                          </button>
                          <div
                            className="job-swipe-content"
                            style={{
                              transform: `translateX(${offset}px)`,
                              transition: swipedListing.id === listing.listing_id && swipedListing.dragging
                                ? 'none'
                                : 'transform 220ms cubic-bezier(0.2, 0.8, 0.2, 1)',
                            }}
                            onPointerDown={(event) => {
                              if (
                                event.target instanceof Element
                                && event.target.closest('input, button, select, textarea, a')
                              ) {
                                listingSwipeStart.current = null
                                return
                              }
                              listingSwipeStart.current = {
                                listingId: listing.listing_id,
                                x: event.clientX,
                                y: event.clientY,
                                offset,
                              }
                              event.currentTarget.setPointerCapture(event.pointerId)
                            }}
                            onPointerMove={(event) => {
                              const start = listingSwipeStart.current
                              if (!start || start.listingId !== listing.listing_id) return
                              const deltaX = event.clientX - start.x
                              const deltaY = event.clientY - start.y
                              if (Math.abs(deltaY) > 24 && Math.abs(deltaY) > Math.abs(deltaX)) {
                                listingSwipeStart.current = null
                                setSwipedListing({
                                  id: listing.listing_id,
                                  offset: start.offset >= 46 ? 92 : 0,
                                  dragging: false,
                                })
                                return
                              }
                              const nextOffset = Math.max(0, Math.min(92, start.offset + deltaX))
                              setSwipedListing({ id: listing.listing_id, offset: nextOffset, dragging: true })
                            }}
                            onPointerUp={() => {
                              const start = listingSwipeStart.current
                              listingSwipeStart.current = null
                              if (start?.listingId !== listing.listing_id) return
                              const currentOffset = swipedListing.id === listing.listing_id
                                ? swipedListing.offset
                                : start.offset
                              setSwipedListing({
                                id: listing.listing_id,
                                offset: currentOffset >= 46 ? 92 : 0,
                                dragging: false,
                              })
                            }}
                            onPointerCancel={() => {
                              const start = listingSwipeStart.current
                              listingSwipeStart.current = null
                              setSwipedListing({
                                id: listing.listing_id,
                                offset: start?.listingId === listing.listing_id && start.offset >= 46
                                  ? 92
                                  : 0,
                                dragging: false,
                              })
                            }}
                          >
                            <div className="job-swipe-grid">
                              <div className="job-card-position">
                                <span className="job-card-label">Position</span>
                                <strong>{listing.title}</strong>
                                <span className="table-secondary">{listing.posted_at || 'Date not provided'}</span>
                              </div>
                              <div>
                                <span className="job-card-label">Match</span>
                                <strong>{listing.match_score ?? 0}%</strong>
                                <span className="table-secondary">{listing.match_reasons || 'No preference match'}</span>
                              </div>
                              <div>
                                <span className="job-card-label">Company</span>
                                <strong>{listing.company || '—'}</strong>
                                {listing.remote && <span className="table-secondary">Remote: {listing.remote}</span>}
                              </div>
                              <div>
                                <span className="job-card-label">Location</span>
                                <strong>{listing.location || '—'}</strong>
                                {listing.salary && <span className="table-secondary">{listing.salary}</span>}
                              </div>
                              <label className="job-card-field">
                                <span className="job-card-label">Status</span>
                                <select
                                  className="row-status"
                                  value={listing.status}
                                  onChange={(event) => updateListing(listing.listing_id, event.target.value, listing.notes)}
                                >
                                  <option value="new">New</option>
                                  <option value="reviewed">Reviewed</option>
                                  <option value="applied">Applied</option>
                                  <option value="interview">Interview</option>
                                  <option value="rejected">Rejected</option>
                                </select>
                              </label>
                              <label className="job-card-field">
                                <span className="job-card-label">Notes</span>
                                <input
                                  className="notes-input"
                                  defaultValue={listing.notes}
                                  aria-label={`Notes for ${listing.title}`}
                                  onBlur={(event) => {
                                    if (event.target.value !== listing.notes) {
                                      updateListing(listing.listing_id, listing.status, event.target.value)
                                    }
                                  }}
                                />
                              </label>
                              <div>
                                <span className="job-card-label">Link</span>
                                {listing.url ? <a className="job-link" href={listing.url} target="_blank" rel="noreferrer">Open</a> : <span>Manual</span>}
                              </div>
                            </div>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <div className="empty">No job listings found</div>
                )}
              </section>
            </>
          )}

          {page === 'settings' && (
            <>
              <section className="panel settings-panel">
                <div className="panel-header"><div><h2>API connection</h2><p>Configure access to the Datake backend</p></div></div>
                <label>API key<input type="password" value={apiKey} onChange={(event) => setApiKey(event.target.value)} placeholder="Optional — only required when enabled on the server" /></label>
                <button className="primary-button" onClick={saveApiKey}>Save API key</button>
              </section>

              <section className="panel settings-panel">
                <div className="panel-header"><div><h2>Job preferences and sources</h2><p>Control which jobs are shown and which approved sources are scraped</p></div></div>
                {preferencesLoading ? <div className="empty-state">Loading preferences...</div> : (
                  <div className="settings-grid">
                    <label>Job titles (comma separated)<input value={titleInput} onChange={(event) => setTitleInput(event.target.value)} placeholder="Data Analyst, Python Developer" /></label>
                    <label className="checkbox-label"><input type="checkbox" checked={jobPreferences.title_match_mode === 'exact'} onChange={(event) => setJobPreferences({...jobPreferences, title_match_mode: event.target.checked ? 'exact' : 'similar'})} /> Exact title matching</label>
                    <p className="settings-help">Exact matches the full title phrase, ignoring capitalization. Similar matches every title word, allowing word order, plurals, and close spelling differences. Title matching only checks job titles.</p>
                    <label>Locations (comma separated)<input value={locationInput} onChange={(event) => setLocationInput(event.target.value)} placeholder="Finland, Remote" /></label>
                    <label>Skills (comma separated)<input value={skillsInput} onChange={(event) => setSkillsInput(event.target.value)} placeholder="Python, SQL, Pandas" /></label>
                    <label>Keywords (comma separated)<input value={keywordsInput} onChange={(event) => setKeywordsInput(event.target.value)} placeholder="Analytics, Automation" /></label>
                    <label>Minimum match score<input type="number" min="0" max="100" value={jobPreferences.minimum_score} onChange={(event) => setJobPreferences({...jobPreferences, minimum_score: Math.max(0, Math.min(100, Number(event.target.value) || 0))})} /></label>
                    <label className="checkbox-label"><input type="checkbox" checked={jobPreferences.remote_only} onChange={(event) => setJobPreferences({...jobPreferences, remote_only: event.target.checked})} /> Remote-only preference</label>
                    <div className="source-discovery">
                      <label htmlFor="company-career-search">Find a company careers page (Beta)</label>
                      <div className="source-search-controls">
                        <input
                          id="company-career-search"
                          value={companySearch}
                          onChange={(event) => setCompanySearch(event.target.value)}
                          onKeyDown={(event) => {
                            if (event.key === 'Enter') {
                              event.preventDefault()
                              void discoverSources()
                            }
                          }}
                          placeholder="Company name, e.g. Danfoss"
                        />
                        <button
                          className="secondary-button"
                          disabled={sourceSearchLoading}
                          onClick={discoverSources}
                        >
                          {sourceSearchLoading ? 'Searching…' : 'Find careers page'}
                        </button>
                      </div>
                      <p className="source-search-hint">
                        {companySearch.trim().length < 2
                          ? 'Type at least 2 characters to see career-page suggestions.'
                          : sourceSearchLoading
                            ? 'Searching career pages…'
                            : 'Suggestions update as you type.'}
                      </p>
                      {sourceSearchError && <p className="source-search-error">{sourceSearchError}</p>}
                      {sourceResults.length > 0 && (
                        <>
                          <p className="source-suggestions-label">Career page suggestions</p>
                          <ul className="source-results" id="career-source-suggestions" aria-live="polite">
                          {sourceResults.map((result) => (
                            <li key={result.url}>
                              <div>
                                <a href={result.url} target="_blank" rel="noreferrer">{result.title}</a>
                                <span>{new URL(result.url).hostname}</span>
                                <p>{result.snippet || 'Public career-page search result.'}</p>
                                {result.scraping_supported ? (
                                  <button className="text-button" onClick={() => addDiscoveredSource(result.url)}>
                                    Add supported source
                                  </button>
                                ) : (
                                  <span className="source-unsupported">
                                    Page found; automatic scraping is not supported for this company yet.
                                  </span>
                                )}
                              </div>
                            </li>
                          ))}
                          </ul>
                        </>
                      )}
                    </div>
                    <label>Approved source URLs (one per line)<textarea rows={4} value={sourcesInput} onChange={(event) => setSourcesInput(event.target.value)} placeholder="https://jobs.nokia.com/en/" /></label>
                  </div>
                )}
                {message && <div className="notice success"><CheckCircle2 size={16} /> {message}</div>}
                <button className="primary-button" disabled={preferencesLoading} onClick={saveJobPreferences}>Save job preferences</button>
              </section>
            </>
          )}
        </div>
      </main>
    </div>
  )
}

function Metric({ label, value, icon }: { label: string; value: number | string; icon: React.ReactNode }) {
  return (
    <div className="metric">
      <div className="metric-icon">{icon}</div>
      <div><span>{label}</span><strong>{value}</strong></div>
    </div>
  )
}

export default App
