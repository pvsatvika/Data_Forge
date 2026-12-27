import { createAuthClient } from '@neon/neon-js/auth';
import { BetterAuthReactAdapter } from '@neon/neon-js/auth/react/adapters';
import {
  AUTH_TOKEN_UNAVAILABLE_MESSAGE,
  AuthTokenUnavailableError,
  isJwtFormat,
  parseJwtExpMs,
  resolveJwtFromClient,
  type MinimalAuthClient,
} from './authToken';

export {
  AUTH_TOKEN_UNAVAILABLE_MESSAGE,
  AuthTokenUnavailableError,
  isJwtFormat,
  parseJwtExpMs,
  resolveJwtFromClient,
};

const rawNeonAuthUrl = (import.meta.env.VITE_NEON_AUTH_URL || '').trim().replace(/\/+$/, '');

export const isAuthConfigured = Boolean(rawNeonAuthUrl);

let cachedJwt: string | null = null;
let cachedJwtExpMs = 0;

export function cacheAuthToken(token: string): void {
  if (!isJwtFormat(token)) return;
  cachedJwt = token.trim();
  cachedJwtExpMs = parseJwtExpMs(cachedJwt);
}

export function clearCachedAuthToken(): void {
  cachedJwt = null;
  cachedJwtExpMs = 0;
}

// Fallback placeholder prevents crash during static render when env is intentionally absent;
// actual auth calls will fail closed with a clear configuration message.
export const authClient = createAuthClient(
  rawNeonAuthUrl || 'https://unconfigured.invalid/auth',
  {
    adapter: BetterAuthReactAdapter({
      fetchOptions: {
        credentials: 'include',
        onSuccess: (ctx: { response?: Response }) => {
          const jwt = ctx?.response?.headers?.get('set-auth-jwt');
          if (jwt && isJwtFormat(jwt)) {
            cacheAuthToken(jwt);
          }
        },
      },
    }),
  }
);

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

  if (forceRefresh) {
    clearCachedAuthToken();
  }

  const token = await resolveJwtFromClient(authClient as unknown as MinimalAuthClient, forceRefresh);
  if (token) {
    cacheAuthToken(token);
    return token;
  }

  clearCachedAuthToken();
  return null;
}
