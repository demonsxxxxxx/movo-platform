import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'

const shell = await readFile(new URL('../src/plugin-client-shell/client.js', import.meta.url), 'utf8')

function boot(search = '') {
  const messages = []
  const slots = {
    entries: () => ['conversation', 'connector', 'details'].map(key => ({ options: { key } })),
    register(options, render) { this.root = { options, render } },
  }
  const ctx = { slots }
  class Service { constructor(context, name) { context[name] = this } }
  const dependencies = {
    react: {}, '@deepseek-ai/cordis': { Service },
    'movo-plugin-conversation-shell': {}, 'movo-plugin-page-status': {},
  }
  const window = {
    location: { search },
    parent: { postMessage: (message, target) => messages.push([message.type, target]) },
    __ModuleLoader__: { load: ({ factory }) => factory(name => dependencies[name]).apply(ctx) },
  }
  vm.runInNewContext(shell, { window, URLSearchParams })
  return { ctx, messages }
}

test('standalone shell provides layout without mounting the native page root', () => {
  const { ctx, messages } = boot('?panel=connector')
  assert.equal(ctx.slots.root.options.name, 'root')
  assert.equal(ctx.layout.activePanel.getSnapshot(), 'connector')
  let notified = 0
  const unsubscribe = ctx.layout.activePanel.subscribe(() => notified++)
  ctx.layout.selectPanel('details')
  assert.equal(ctx.layout.activePanel.getSnapshot(), 'details')
  assert.throws(() => ctx.layout.selectPanel('conversation'), /not registered/)
  assert.equal(ctx.layout.activePanel.getSnapshot(), 'details')
  ctx.layout.selectPanel('details')
  assert.equal(notified, 1)
  unsubscribe()
  ctx.layout.selectPanel(null)
  assert.deepEqual(messages, [['movo:plugin-close', '*']])
  assert.equal(notified, 1)
})

test('conversation surface keeps its own root and does not expose standalone layout', () => {
  const { ctx } = boot('?surface=conversation')
  assert.ok(ctx.slots.root.options.children['conversation.view'])
  assert.equal(ctx.layout, undefined)
})
