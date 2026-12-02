import type { AdminProfile } from '@/stores/auth';

type EnterpriseLoginConfig = { enabled: boolean; adLoginUrl: string | null };
const base = '/askai-api/api/auth/enterprise';
const skipAutoKey = 'movo-admin-skip-auto-ad';
let skipAuto = false;

export function shouldAutomaticallySignInWithAd(): boolean {
  try { return !skipAuto && sessionStorage.getItem(skipAutoKey) !== '1'; } catch { return !skipAuto; }
}

export function skipAutomaticAdSignIn(): void {
  skipAuto = true;
  try { sessionStorage.setItem(skipAutoKey, '1'); } catch { /* Storage may be disabled. */ }
}

function requestSignal(signal: AbortSignal | undefined, timeout: number): AbortSignal {
  const deadline = AbortSignal.timeout(timeout);
  return signal ? AbortSignal.any([signal, deadline]) : deadline;
}

export async function loadEnterpriseLogin(signal?: AbortSignal): Promise<EnterpriseLoginConfig> {
  const response = await fetch(`${base}/config`, { cache: 'no-store', signal: requestSignal(signal, 8000) });
  if (!response.ok) throw new Error('Enterprise login configuration unavailable');
  return await response.json();
}

export async function loginWithEnterpriseAd(adLoginUrl: string, signal?: AbortSignal): Promise<{ token: string; profile: AdminProfile }> {
  const response = await fetch(adLoginUrl, {
    credentials: 'include', cache: 'no-store', redirect: 'error', signal: requestSignal(signal, 10000),
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) throw new Error('Company sign-in failed');
  const result: unknown = await response.json();
  const token = Array.isArray(result) ? result[0]?.token : null;
  if (typeof token !== 'string' || !token || token.length > 8192) throw new Error('Company sign-in failed');
  const exchange = await fetch(`${base}/login/admin`, {
    method: 'POST', cache: 'no-store', signal: requestSignal(signal, 18000), headers: { Authorization: `Bearer ${token}` },
  });
  if (!exchange.ok) throw new Error('Company admin sign-in failed');
  const { data } = await exchange.json();
  if (!data?.token || !data?.profile?.username) throw new Error('Company admin sign-in failed');
  if (!signal?.aborted) {
    skipAuto = false;
    try { sessionStorage.removeItem(skipAutoKey); } catch { /* Storage may be disabled. */ }
  }
  return data;
}
