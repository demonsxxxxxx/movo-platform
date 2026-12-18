import { watch, type Ref } from 'vue'
import { entryVisibilityReady, viewEntryVisible } from './useEntryVisibility'
import { t } from './i18n'

export type AppView = 'chat' | 'skills' | 'plugins' | 'tools' | 'knowledge'
  | 'team-spaces' | 'skill-config' | 'composite-editor' | 'token-usage' | 'scheduled-tasks' | 'inbox' | 'desktop-history'

export const desktopHistoryPath = '/desktop-history'

export function desktopTurnHref(id: string): string {
  return `${desktopHistoryPath}?desktop-turn=${encodeURIComponent(id)}`
}

export function resolveViewFromPath(pathname: string, search = ''): AppView {
  const path = String(pathname || '/').replace(/\/+$/, '') || '/'
  if (path === '/usage' || path === '/token-usage') return 'token-usage'
  if (path === '/skills') return 'skills'
  if (path === '/plugins') return 'plugins'
  if (path === '/tools') return 'tools'
  if (path === '/knowledge') return 'knowledge'
  if (path === '/team-spaces') return 'team-spaces'
  if (path === '/scheduled-tasks') return 'scheduled-tasks'
  if (path === desktopHistoryPath || (path === '/' && new URLSearchParams(search).has('desktop-turn'))) return 'desktop-history'
  if (path === '/inbox') return 'inbox'
  return 'chat'
}

function routePathForView(view: AppView): string {
  if (view === 'token-usage') return '/usage'
  if (view === 'tools') return '/tools'
  if (view === 'knowledge') return '/knowledge'
  if (view === 'team-spaces') return '/team-spaces'
  if (view === 'scheduled-tasks') return '/scheduled-tasks'
  if (view === 'desktop-history') return desktopHistoryPath
  if (view === 'inbox') return '/inbox'
  if (view === 'skills' || view === 'skill-config' || view === 'composite-editor') return '/skills'
  if (view === 'plugins') return '/plugins'
  return '/'
}

export function useAppNavigation(currentView: Ref<AppView>, closeSessionSearch: () => void, notifyUnavailable?: (message: string) => void) {
  function navigateTo(view: AppView, replace = false): void {
    if (!viewEntryVisible(view)) {
      if (entryVisibilityReady()) notifyUnavailable?.(t('app.entryUnavailable'))
      view = 'chat'
    }
    currentView.value = view
    if (typeof window === 'undefined') return
    const nextPath = routePathForView(view)
    const currentPath = window.location.pathname || '/'
    if (currentPath === nextPath && !(view === 'chat' && new URLSearchParams(window.location.search).has('desktop-turn'))) return
    window.history[replace ? 'replaceState' : 'pushState']({}, '', nextPath)
  }

  function handlePopState(): void {
    currentView.value = resolveViewFromPath(window.location.pathname, window.location.search)
    if (currentView.value !== 'chat') closeSessionSearch()
  }

  watch(() => [currentView.value, entryVisibilityReady(), viewEntryVisible(currentView.value)], () => {
    if (entryVisibilityReady() && !viewEntryVisible(currentView.value)) navigateTo(currentView.value, true)
  }, { immediate: true })

  return { navigateTo, handlePopState }
}
