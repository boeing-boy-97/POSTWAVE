/**
 * Unit tests for where the session token is kept. Browser storage is replaced with an in-memory fake.
 * No network call is made.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { clearStoredToken, getStoredToken, storeToken, TOKEN_KEY } from './session';

function fakeStorage(): Storage {
  const data = new Map<string, string>();
  return {
    getItem: (k: string) => (data.has(k) ? (data.get(k) as string) : null),
    setItem: (k: string, v: string) => void data.set(k, String(v)),
    removeItem: (k: string) => void data.delete(k),
    clear: () => data.clear(),
    key: () => null,
    get length() {
      return data.size;
    },
  } as Storage;
}

describe('session token storage', () => {
  let local: Storage;
  let session: Storage;

  beforeEach(() => {
    local = fakeStorage();
    session = fakeStorage();
    vi.stubGlobal('localStorage', local);
    vi.stubGlobal('sessionStorage', session);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps the token across browser restarts when "keep me signed in" is on', () => {
    storeToken('t1', true);
    expect(local.getItem(TOKEN_KEY)).toBe('t1');
    expect(session.getItem(TOKEN_KEY)).toBeNull();
    expect(getStoredToken()).toBe('t1');
  });

  it('keeps the token only for the browser session when "keep me signed in" is off', () => {
    storeToken('t2', false);
    expect(session.getItem(TOKEN_KEY)).toBe('t2');
    expect(local.getItem(TOKEN_KEY)).toBeNull();
    expect(getStoredToken()).toBe('t2');
  });

  it('never leaves an older token behind in the other store', () => {
    storeToken('old', true);
    storeToken('new', false);
    expect(local.getItem(TOKEN_KEY)).toBeNull();
    expect(getStoredToken()).toBe('new');
  });

  it('clears both stores on sign-out', () => {
    storeToken('t3', true);
    clearStoredToken();
    expect(getStoredToken()).toBeNull();
  });
});
