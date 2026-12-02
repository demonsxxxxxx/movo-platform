window.__ModuleLoader__.load({
  id: 'movo-plugin-client-shell',
  factory(require) {
    const React = require('react')
    const { Service } = require('@deepseek-ai/cordis')
    const conversation = require('movo-plugin-conversation-shell')
    const { Waiting, Boundary, Status } = require('movo-plugin-page-status')
    return {
      inject: ['slots', 'sessions'],
      apply(ctx) {
        const conversationMode = new URLSearchParams(window.location.search).get('surface') === 'conversation'
        class PluginWorkspaceNavigation extends Service {
          constructor() { super(ctx, 'uiWorkspace') }
          openSession(sessionId) {
            if (typeof sessionId !== 'string' || !sessionId) return
            window.dispatchEvent(new CustomEvent('movo:plugin-open-session', { detail: { sessionId } }))
            if (window.parent !== window) {
              window.parent.postMessage({ type: 'movo:plugin-open-session', sessionId }, '*')
            }
          }
        }
        new PluginWorkspaceNavigation()
        const panelKeys = () => ctx.slots.entries('main')
          .map(entry => entry.options.key).filter(key => key && key !== 'conversation')
        let layout
        if (!conversationMode) {
          // The native layout also owns a root view. Only bridge standalone panel actions here.
          class PluginPanelNavigation extends Service {
            constructor() {
              super(ctx, 'layout')
              let selection = new URLSearchParams(window.location.search).get('panel')
              const listeners = new Set()
              this.activePanel = {
                getSnapshot: () => selection,
                subscribe: notify => {
                  listeners.add(notify)
                  return () => listeners.delete(notify)
                },
              }
              this.selectPanel = id => {
                if (id === null && window.parent !== window) {
                  window.parent.postMessage({ type: 'movo:plugin-close' }, '*')
                  return
                }
                if (id !== null && !panelKeys().includes(id)) throw new Error('Plugin panel is not registered')
                if (id === selection) return
                selection = id
                listeners.forEach(notify => notify())
              }
            }
          }
          layout = new PluginPanelNavigation()
        }
        ctx.slots.register({
          name: 'root',
          children: conversationMode
            ? { 'conversation.view': { kind: 'list', scope: 'session' } }
            : { main: { kind: 'keyed', scope: 'root' },
                'sidebar.panellist': { kind: 'list', scope: 'root' } },
        }, ({ renderSlot, SessionProvider }) => {
          if (conversationMode) {
            return conversation.render(ctx, SessionProvider, renderSlot)
          }
          const [failed, setFailed] = React.useState(false)
          React.useEffect(() => ctx.slots.onEntryError(() => setFailed(true)), [])
          React.useSyncExternalStore(
            React.useCallback(notify => ctx.slots.subscribe('main', notify), []),
            React.useCallback(() => ctx.slots.getVersion('main'), []),
          )
          const active = React.useSyncExternalStore(layout.activePanel.subscribe, layout.activePanel.getSnapshot)
          // The isolated boot contains one plugin and the native conversation page.
          // Runtime fiber names are not stable package identifiers.
          const keys = panelKeys()
          const key = keys.includes(active) ? active : keys[0]
          return React.createElement('main', {
            style: { width: '100%', height: '100vh', overflow: 'hidden', background: '#fff' },
          },
          keys.length > 1 ? React.createElement('nav', {
            style: { display: 'flex', gap: 8, padding: 12, borderBottom: '1px solid #e5e7eb' },
          }, keys.map(panel => React.createElement('button', {
            key: panel,
            type: 'button',
            onClick: () => layout.selectPanel(panel),
            'aria-current': panel === key ? 'page' : undefined,
            style: { border: 0, padding: '8px 12px', cursor: 'pointer', background: panel === key ? '#eaf1ff' : 'transparent' },
          }, panel))) : null,
          failed ? React.createElement(Status, { failed: true })
            : key ? React.createElement(Boundary, { key }, renderSlot('main', {}, { entryKey: key }))
            : React.createElement(Waiting))
        })
      },
    }
  },
})
