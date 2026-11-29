import { BrowserRouter, Routes, Route, NavLink, Outlet } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Shield, LayoutDashboard, BookOpen, Settings, ExternalLink } from 'lucide-react'
import { Dashboard } from './pages/Dashboard'
import { ProposalDetail } from './pages/ProposalDetail'
import { AuditLog } from './pages/AuditLog'
import { PolicyEditor } from './components/PolicyEditor'
import { HealthBadge } from './components/HealthBadge'
import { cn } from './lib/utils'

const qc = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 1000,
      retry: 1,
    },
  },
})

function Layout() {
  const navLinkClass = ({ isActive }: { isActive: boolean }) =>
    cn(
      'flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors',
      isActive
        ? 'bg-zinc-800 text-zinc-100'
        : 'text-zinc-500 hover:text-zinc-200 hover:bg-zinc-800/50'
    )

  return (
    <div className="flex min-h-screen bg-zinc-950">
      {/* Sidebar */}
      <aside className="w-56 shrink-0 flex flex-col border-r border-zinc-800 bg-zinc-950 sticky top-0 h-screen overflow-y-auto">
        {/* Logo */}
        <div className="px-4 py-5 flex items-center gap-2.5 border-b border-zinc-800">
          <Shield size={20} className="text-emerald-400 shrink-0" />
          <span className="font-semibold text-zinc-100 tracking-tight">FlagGuard</span>
        </div>

        {/* Nav */}
        <nav className="flex-1 px-3 py-4 space-y-1">
          <NavLink to="/" end className={navLinkClass}>
            <LayoutDashboard size={15} /> Dashboard
          </NavLink>
          <NavLink to="/audit" className={navLinkClass}>
            <BookOpen size={15} /> Audit Log
          </NavLink>
          <NavLink to="/policy" className={navLinkClass}>
            <Settings size={15} /> Policy
          </NavLink>
        </nav>

        {/* Footer: health */}
        <div className="px-4 py-4 border-t border-zinc-800 space-y-3">
          <HealthBadge deep={false} />
          <a
            href="https://github.com/sayan-1907/FlagGuard"
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-1.5 text-xs text-zinc-600 hover:text-zinc-400 transition-colors"
          >
            <ExternalLink size={11} /> GitHub
          </a>
        </div>
      </aside>

      {/* Main */}
      <main className="flex-1 overflow-y-auto">
        <div className="max-w-6xl mx-auto px-6 py-6">
          <Outlet />
        </div>
      </main>
    </div>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={qc}>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="proposals/:id" element={<ProposalDetail />} />
            <Route path="audit" element={<AuditLog />} />
            <Route path="policy" element={
              <div className="space-y-4">
                <h2 className="text-lg font-semibold text-zinc-100">Scoring Policy</h2>
                <PolicyEditor />
              </div>
            } />
          </Route>
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  )
}
