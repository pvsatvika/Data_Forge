export const AUTH_TOKEN_UNAVAILABLE_MESSAGE =
  'Your authenticated session token could not be retrieved. Please sign in again. If this persists in Microsoft Edge or Safari, allow third-party cookies for this site or adjust Tracking Prevention.';

export class AuthTokenUnavailableError extends Error {
  readonly code = 'AUTH_TOKEN_UNAVAILABLE';
  constructor(message = AUTH_TOKEN_UNAVAILABLE_MESSAGE) {
    super(message);
    this.name = 'AuthTokenUnavailableError';
  }
}

export function isJwtFormat(value: unknown): value is string {
  if (typeof value !== 'string') return false;
  const parts = value.trim().split('.');
  return parts.length === 3 && parts.every((p) => p.length > 0);
}

export function parseJwtExpMs(token: string): number {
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

export type MinimalAuthClient = {
  getSession: (input?: {
    fetchOptions?: { headers?: Record<string, string>; credentials?: RequestCredentials };
  }) => Promise<{ data?: { session?: { token?: unknown } | null } | null } | null>;
  token?: (input?: {
    fetchOptions?: { credentials?: RequestCredentials };
  }) => Promise<{ data?: { token?: unknown } | null } | null>;
};

/**
 * Resolve a valid 3-part EdDSA JWT from Neon Managed Better Auth.
 *
 * Background: @neon/auth caches the opaque session object returned by /sign-in/email
 * in memory for 60s, while better-auth's JWT plugin only emits `set-auth-jwt` on
 * `/get-session`. Bypassing that stale cache with `X-Force-Fetch` (stripped by
 * @neon/auth before network fetch) ensures a real `/get-session` request retrieves
 * the EdDSA JWT before falling back to `/token`.
 */
export async function resolveJwtFromClient(
  client: MinimalAuthClient,
  forceRefresh = false
): Promise<string | null> {
  // 1. Try standard getSession() first unless forcing refresh
  if (!forceRefresh) {
    try {
      const sessionRes = await client.getSession();
      const sessionToken = sessionRes?.data?.session?.token;
      if (isJwtFormat(sessionToken)) {
        return sessionToken.trim();
      }
    } catch {
      // Fall through to forced refresh
    }
  }

  // 2. Bypass @neon/auth's 60s in-memory session cache to fetch fresh `set-auth-jwt`
  try {
    const freshSessionRes = await client.getSession({
      fetchOptions: {
        credentials: 'include',
        headers: { 'X-Force-Fetch': '1' },
      },
    });
    const freshToken = freshSessionRes?.data?.session?.token;
    if (isJwtFormat(freshToken)) {
      return freshToken.trim();
    }
  } catch {
    // Fall through to /token fallback
  }

  // 3. Fallback to /token endpoint
  try {
    const tokenRes = await client.token?.({
      fetchOptions: { credentials: 'include' },
    });
    const endpointToken = tokenRes?.data?.token;
    if (isJwtFormat(endpointToken)) {
      return endpointToken.trim();
    }
  } catch {
    // Return null so caller fails closed without sending unauthenticated requests
  }

  return null;
}
