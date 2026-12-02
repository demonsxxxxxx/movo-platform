import { resolveDshInstallation } from './installation.mjs'
import { pathToFileURL } from 'node:url'
import { ENTERPRISE_MCP_CREDENTIAL } from '../enterprise-mcp-login.mjs'

const installation = await resolveDshInstallation()
const { LocalCredentialProvider } = await import(pathToFileURL(installation.resolveDependency('@deepseek-ai/dsh-credentials-local')).href)

// Preserve the official provider for ordinary credentials. The reserved
// reference is never read from, nor written to, the store or environment.
export default class EnterpriseMcpCredentialProvider extends LocalCredentialProvider {
  async resolve(ref) {
    if (ref !== ENTERPRISE_MCP_CREDENTIAL) return super.resolve(ref)
    const value = await this.ctx.get('enterpriseAuth')?.accessToken()
    return value ? { value, source: 'enterprise-auth' } : undefined
  }

  set(ref, value) {
    if (ref === ENTERPRISE_MCP_CREDENTIAL) throw new Error('Managed by MOVO AD sign-in')
    return super.set(ref, value)
  }
}
