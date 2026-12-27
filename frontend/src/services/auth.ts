import { createAuthClient } from '@neon/neon-js/auth';
import { BetterAuthReactAdapter } from '@neon/neon-js/auth/react/adapters';

const rawNeonAuthUrl = (import.meta.env.VITE_NEON_AUTH_URL || '').trim().replace(/\/+$/, '');

export const isAuthConfigured = Boolean(rawNeonAuthUrl);

// Fallback placeholder prevents crash during static render when env is intentionally absent;
// actual auth calls will fail closed with a clear configuration message.
export const authClient = createAuthClient(
  rawNeonAuthUrl || 'https://unconfigured.invalid/auth',
  {
    adapter: BetterAuthReactAdapter({
      fetchOptions: {
        credentials: 'include',
      },
    }),
  }
);

let cachedJwt: string | null = null;
let cachedJwtExpMs = 0;

function parseJwtExpMs(token: string): number {
  try {
    const parts = token.split('.');
    if (parts.length !== 3) return 0;
    const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
    const payload = JSON.parse(atob(padded));
    return typeof payload.exp === 'number' ? payload.exp * 1000 : 0;
  } catch {
    return 0;
  }
}

export function clearCachedAuthToken(): void {
  cachedJwt = null;
  cachedJwtExpMs = 0;
}

/**
 * Retrieve a fresh EdDSA JWT from Neon Managed Better Auth for FastAPI Bearer requests.
 * Refreshes automatically when within 60 seconds of expiry (tokens are short-lived, ~15 min).
 */
export async function getAuthToken(forceRefresh = false): Promise<string | null> {
  if (!isAuthConfigured) return null;

  const now = Date.now();
  if (!forceRefresh && cachedJwt && cachedJwtExpMs > now + 60_000) {
    return cachedJwt;
  }

  try {
    const tokenRes = await (authClient as any).token?.();
    const token: string | undefined = tokenRes?.data?.token;
    if (token && typeof token === 'string') {
      cachedJwt = token;
      cachedJwtExpMs = parseJwtExpMs(token);
      return token;
    }

    const sessionRes = await authClient.getSession();
    const fallbackToken: string | undefined = (sessionRes?.data?.session as any)?.token;
    if (fallbackToken && typeof fallbackToken === 'string' && fallbackToken.split('.').length === 3) {
      cachedJwt = fallbackToken;
      cachedJwtExpMs = parseJwtExpMs(fallbackToken);
      return fallbackToken;
    }
  } catch {
    clearCachedAuthToken();
  }

  clearCachedAuthToken();
  return null;
}
