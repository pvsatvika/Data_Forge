import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isJwtFormat,
  parseJwtExpMs,
  resolveJwtFromClient,
  AuthTokenUnavailableError,
} from '../frontend/src/services/authToken.ts';
import { n as BETTER_AUTH_CACHE, r as BETTER_AUTH_HOOKS } from '../frontend/node_modules/@neon/auth/dist/adapter-core.js';

const FAKE_JWT_HEADER = Buffer.from(JSON.stringify({ alg: 'EdDSA', kid: 'test-kid' })).toString('base64url');
const makeJwt = (expSeconds) => {
  const payload = Buffer.from(JSON.stringify({ sub: 'user-123', exp: expSeconds })).toString('base64url');
  return `${FAKE_JWT_HEADER}.${payload}.c2lnbmF0dXJl`;
};

test('reproduces @neon/auth caching opaque non-JWT token after sign-in', async () => {
  BETTER_AUTH_CACHE.clearSessionCache();
  BETTER_AUTH_HOOKS.signIn.onSuccess({
    session: { id: 'sess_1', token: 'opaqueSessionTokenNotJwt' },
    user: { id: 'user_1', email: 'test@example.com' },
  });
  const cachedRes = await BETTER_AUTH_HOOKS.getSession.beforeFetch();
  assert.ok(cachedRes, 'Expected @neon/auth beforeFetch to serve cached session');
  const cachedBody = await cachedRes.json();
  assert.equal(isJwtFormat(cachedBody.session.token), false);
  BETTER_AUTH_CACHE.clearSessionCache();
});

test('resolveJwtFromClient bypasses stale opaque cached session via X-Force-Fetch', async () => {
  const expectedJwt = makeJwt(Math.floor(Date.now() / 1000) + 900);
  const calls = [];
  const client = {
    getSession: async (input) => {
      calls.push({ kind: 'getSession', headers: input?.fetchOptions?.headers ?? {} });
      if (input?.fetchOptions?.headers?.['X-Force-Fetch'] === '1') {
        return { data: { session: { token: expectedJwt } } };
      }
      return { data: { session: { token: 'opaqueSessionTokenNotJwt' } } };
    },
    token: async () => {
      calls.push({ kind: 'token' });
      throw new Error('401 Unauthorized (blocked third-party cookie)');
    },
  };

  const resolved = await resolveJwtFromClient(client, false);
  assert.equal(resolved, expectedJwt);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].headers['X-Force-Fetch'], '1');
});

test('resolveJwtFromClient skips cached getSession when forceRefresh is true', async () => {
  const expectedJwt = makeJwt(Math.floor(Date.now() / 1000) + 900);
  const calls = [];
  const client = {
    getSession: async (input) => {
      calls.push(input?.fetchOptions?.headers ?? {});
      return { data: { session: { token: expectedJwt } } };
    },
  };

  const resolved = await resolveJwtFromClient(client, true);
  assert.equal(resolved, expectedJwt);
  assert.equal(calls.length, 1);
  assert.equal(calls[0]['X-Force-Fetch'], '1');
});

test('resolveJwtFromClient falls back to /token when forced getSession returns no JWT', async () => {
  const fallbackJwt = makeJwt(Math.floor(Date.now() / 1000) + 900);
  const client = {
    getSession: async () => ({ data: { session: { token: 'opaque-only' } } }),
    token: async (input) => {
      assert.equal(input?.fetchOptions?.credentials, 'include');
      return { data: { token: fallbackJwt } };
    },
  };

  const resolved = await resolveJwtFromClient(client, false);
  assert.equal(resolved, fallbackJwt);
});

test('resolveJwtFromClient fails closed (null) when cookies are blocked on all endpoints', async () => {
  const client = {
    getSession: async () => ({ data: null }),
    token: async () => {
      throw new Error('401 Unauthorized');
    },
  };

  const resolved = await resolveJwtFromClient(client, false);
  assert.equal(resolved, null);
  const err = new AuthTokenUnavailableError();
  assert.equal(err.code, 'AUTH_TOKEN_UNAVAILABLE');
  assert.match(err.message, /Microsoft Edge/i);
});

test('resolveJwtFromClient rejects opaque tokens from both getSession and /token', async () => {
  const client = {
    getSession: async () => ({ data: { session: { token: 'not-a-jwt' } } }),
    token: async () => ({ data: { token: 'also-not-a-jwt' } }),
  };

  assert.equal(await resolveJwtFromClient(client, false), null);
});

test('parseJwtExpMs decodes base64url exp and handles malformed input safely', () => {
  const expSec = Math.floor(Date.now() / 1000) + 600;
  assert.equal(parseJwtExpMs(makeJwt(expSec)), expSec * 1000);
  assert.equal(parseJwtExpMs('invalid.token'), 0);
  assert.equal(parseJwtExpMs('a.!!!.c'), 0);
});
