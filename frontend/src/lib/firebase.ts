import { initializeApp, getApp, getApps } from 'firebase/app';
import { browserLocalPersistence, browserSessionPersistence, getAuth, setPersistence } from 'firebase/auth';

/**
 * Firebase web config. These identifiers are public by design (Firebase web apiKey is not a secret).
 * Access is controlled by Firebase Authentication settings and the server-side ID token check.
 * Override per environment with VITE_FIREBASE_* variables.
 */
const config = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY || 'AIzaSyDEvtGaMtxS_ugPmULwPbe5UdfasyVoxcE',
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN || 'gen-lang-client-0791330230.firebaseapp.com',
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID || 'gen-lang-client-0791330230',
  storageBucket: import.meta.env.VITE_FIREBASE_STORAGE_BUCKET || 'gen-lang-client-0791330230.firebasestorage.app',
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID || '366199448760',
  appId: import.meta.env.VITE_FIREBASE_APP_ID || '1:366199448760:web:cb3c9c4daa04c9b5cb404d',
};

export const firebaseApp = getApps().length ? getApp() : initializeApp(config);
export const firebaseAuth = getAuth(firebaseApp);

/** "Keep me signed in" on: the Firebase session survives a browser restart. Off: it ends with the browser session. */
export async function applyRememberPreference(remember: boolean): Promise<void> {
  await setPersistence(firebaseAuth, remember ? browserLocalPersistence : browserSessionPersistence);
}

/** Turns a Firebase or network error into a message that is safe to show. Never shows provider internals. */
export function describeAuthError(err: unknown): string {
  const code = typeof err === 'object' && err && 'code' in err ? String((err as { code: unknown }).code) : '';
  switch (code) {
    case 'auth/invalid-credential':
    case 'auth/wrong-password':
    case 'auth/user-not-found':
    case 'auth/invalid-login-credentials':
      return 'Incorrect email or password.';
    case 'auth/email-already-in-use':
      return 'An account with this email already exists. Please sign in instead.';
    case 'auth/invalid-email':
      return 'Please enter a valid email address.';
    case 'auth/weak-password':
      return 'Password is too weak. Use at least 8 characters.';
    case 'auth/too-many-requests':
      return 'Too many attempts. Please wait a moment and try again.';
    case 'auth/network-request-failed':
      return 'Could not reach the sign-in service. Check your connection and try again.';
    case 'auth/unauthorized-domain':
      return 'This site is not authorized for sign-in yet. Ask the administrator to add it in Firebase.';
    case 'auth/operation-not-allowed':
      return 'This sign-in method is not enabled yet.';
    case 'auth/popup-closed-by-user':
    case 'auth/cancelled-popup-request':
      return 'Google sign-in was cancelled.';
    case 'auth/popup-blocked':
      return 'Your browser blocked the Google sign-in window. Allow pop-ups and try again.';
    default:
      // Errors thrown by our own API client already carry a safe, user-facing message.
      return err instanceof Error && !code ? err.message : 'Sign-in failed. Please try again.';
  }
}
