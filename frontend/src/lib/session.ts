/**
 * Where the app session token lives.
 *
 * "Keep me signed in" on: localStorage (survives closing the browser).
 * "Keep me signed in" off: sessionStorage (cleared when the tab or browser closes).
 */

export const TOKEN_KEY = 'postwave_auth_token';

export function getStoredToken(): string | null {
  return localStorage.getItem(TOKEN_KEY) ?? sessionStorage.getItem(TOKEN_KEY);
}

export function storeToken(token: string, remember: boolean): void {
  clearStoredToken();
  (remember ? localStorage : sessionStorage).setItem(TOKEN_KEY, token);
}

export function clearStoredToken(): void {
  localStorage.removeItem(TOKEN_KEY);
  sessionStorage.removeItem(TOKEN_KEY);
}
