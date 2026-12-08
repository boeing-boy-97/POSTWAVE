import React, { createContext, useContext, useState, useEffect } from 'react';
import {
  createUserWithEmailAndPassword,
  GoogleAuthProvider,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  signOut as firebaseSignOut,
  updateProfile,
  type User as FirebaseUser,
} from 'firebase/auth';
import { api } from './api';
import { firebaseAuth, describeAuthError } from './firebase';

export interface User {
  id: string;
  name: string;
  email: string;
  avatarUrl?: string | null;
  createdAt?: string;
}

interface AuthContextType {
  user: User | null;
  token: string | null;
  loading: boolean;
  signin: (email: string, password: string) => Promise<void>;
  signup: (name: string, email: string, password: string) => Promise<void>;
  googleSignin: () => Promise<void>;
  resetPassword: (email: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextType>({
  user: null,
  token: null,
  loading: true,
  signin: async () => {},
  signup: async () => {},
  googleSignin: async () => {},
  resetPassword: async () => {},
  logout: () => {},
});

const TOKEN_KEY = 'postwave_auth_token';

/**
 * Firebase Authentication is the only web sign-in. The browser keeps the Firebase session; the app keeps
 * its own session token (postwave_auth_token) that the API checks on every request.
 */
export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(localStorage.getItem(TOKEN_KEY));
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    const initAuth = async () => {
      const storedToken = localStorage.getItem(TOKEN_KEY);
      if (storedToken) {
        try {
          const userData = await api.getMe();
          setUser(userData);
          setToken(storedToken);
        } catch {
          console.warn('Session expired or invalid, logging out.');
          localStorage.removeItem(TOKEN_KEY);
          setUser(null);
          setToken(null);
        }
      }
      setLoading(false);
    };

    initAuth();

    const onExpired = () => {
      setUser(null);
      setToken(null);
    };
    window.addEventListener('postwave:session-expired', onExpired);
    return () => window.removeEventListener('postwave:session-expired', onExpired);
  }, []);

  // Exchanges a Firebase identity for the app session. Only called with a verified email.
  const establishSession = async (fbUser: FirebaseUser) => {
    const idToken = await fbUser.getIdToken();
    const res = await api.firebaseSignIn(idToken);
    localStorage.setItem(TOKEN_KEY, res.token);
    setToken(res.token);
    setUser(res.user);
  };

  const signin = async (email: string, password: string) => {
    try {
      const cred = await signInWithEmailAndPassword(firebaseAuth, email.trim(), password);
      if (!cred.user.emailVerified) {
        await sendEmailVerification(cred.user).catch(() => undefined);
        await firebaseSignOut(firebaseAuth).catch(() => undefined);
        throw new Error('Verify your email first. We sent a new verification link to your inbox.');
      }
      await establishSession(cred.user);
    } catch (err) {
      throw new Error(describeAuthError(err));
    }
  };

  // Creates the Firebase account and sends a verification email. The user signs in after verifying.
  const signup = async (name: string, email: string, password: string) => {
    try {
      const cred = await createUserWithEmailAndPassword(firebaseAuth, email.trim(), password);
      await updateProfile(cred.user, { displayName: name.trim() });
      await sendEmailVerification(cred.user);
      await firebaseSignOut(firebaseAuth);
    } catch (err) {
      throw new Error(describeAuthError(err));
    }
  };

  const googleSignin = async () => {
    try {
      const cred = await signInWithPopup(firebaseAuth, new GoogleAuthProvider());
      await establishSession(cred.user);
    } catch (err) {
      throw new Error(describeAuthError(err));
    }
  };

  // Always gives the same confirmation, so the form cannot reveal which emails have accounts.
  const resetPassword = async (email: string) => {
    try {
      await sendPasswordResetEmail(firebaseAuth, email.trim());
    } catch (err) {
      const code = typeof err === 'object' && err && 'code' in err ? String((err as { code: unknown }).code) : '';
      if (code === 'auth/invalid-email') throw new Error(describeAuthError(err));
      if (code === 'auth/too-many-requests' || code === 'auth/network-request-failed') {
        throw new Error(describeAuthError(err));
      }
    }
  };

  const logout = () => {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setUser(null);
    firebaseSignOut(firebaseAuth).catch(() => undefined);
  };

  return (
    <AuthContext.Provider value={{ user, token, loading, signin, signup, googleSignin, resetPassword, logout }}>
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => useContext(AuthContext);
