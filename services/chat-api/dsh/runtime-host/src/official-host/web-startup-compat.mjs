export const name = 'movo-web-startup-compat'

export function apply(ctx) {
  ctx.provide('webStartup', {
    host: '127.0.0.1',
    port: 0,
    openBrowser: false,
    trustedHosts: [],
  })
  // Older bundles use this service to mount their own HTTP routes. MOVO's
  // dedicated plugin origin still mediates browser access to those routes.
  ctx.provide('webRuntime', Object.freeze({ trustedHosts: Object.freeze([]) }))
}
