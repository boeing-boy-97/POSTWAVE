import React, { createContext, useContext, useState, useEffect } from 'react';
import { onAuthStateChanged, signInWithPopup, signOut } from 'firebase/auth';
import { api } from './api';
import { auth, googleProvider, syncUserProfileToFirestore } from './firebase';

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
  authReady: boolean;
  signin: (email: string, password: string) => Promise<void>;
  signup: (name: string, email: string, password: string) => Promise<void>;
  signInWithGoogle: () => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType>({
  user: null,
  token: null,
  loading: true,
  authReady: false,
  signin: async () => {},
  signup: async () => {},
  signInWithGoogle: async () => {},
  logout: async () => {},
});

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(localStorage.getItem('postwave_auth_token'));
  const [loading, setLoading] = useState<boolean>(true);
  const [authReady, setAuthReady] = useState<boolean>(false);

  useEffect(() => {
    let active = true;

    const unsubscribe = onAuthStateChanged(auth, async (firebaseUser) => {
      if (!active) return;

      if (firebaseUser) {
        try {
          await syncUserProfileToFirestore(firebaseUser);
          const storedToken = localStorage.getItem('postwave_auth_token');
          if (storedToken) {
            try {
              const userData = await api.getMe();
              if (active) {
                setUser(userData);
                setToken(storedToken);
                setAuthReady(true);
                setLoading(false);
                return;
              }
            } catch {
              // Stored backend JWT expired or server restarted; exchange fresh Firebase ID token
            }
          }

          const idToken = await firebaseUser.getIdToken();
          const res = await api.firebaseAuth(idToken);
          localStorage.setItem('postwave_auth_token', res.token);
          if (active) {
            setToken(res.token);
            setUser(res.user);
          }
        } catch (err) {
          console.warn('Failed to synchronize Firebase session:', err);
          localStorage.removeItem('postwave_auth_token');
          if (active) {
            setUser(null);
            setToken(null);
          }
        }
      } else {
        const storedToken = localStorage.getItem('postwave_auth_token');
        if (storedToken) {
          try {
            const userData = await api.getMe();
            if (active) {
              setUser(userData);
              setToken(storedToken);
            }
          } catch {
            localStorage.removeItem('postwave_auth_token');
            if (active) {
              setUser(null);
              setToken(null);
            }
          }
        } else if (active) {
          setUser(null);
          setToken(null);
        }
      }

      if (active) {
        setAuthReady(true);
        setLoading(false);
      }
    });

    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  const signin = async (email: string, password: string) => {
    const res = await api.signin({ email, password });
    localStorage.setItem('postwave_auth_token', res.token);
    setToken(res.token);
    setUser(res.user);
  };

  const signup = async (name: string, email: string, password: string) => {
    const res = await api.signup({ name, email, password });
    localStorage.setItem('postwave_auth_token', res.token);
    setToken(res.token);
    setUser(res.user);
  };

  const signInWithGoogle = async () => {
    const credential = await signInWithPopup(auth, googleProvider);
    await syncUserProfileToFirestore(credential.user);
    const idToken = await credential.user.getIdToken();
    const res = await api.firebaseAuth(idToken);
    localStorage.setItem('postwave_auth_token', res.token);
    setToken(res.token);
    setUser(res.user);
  };

  const logout = async () => {
    localStorage.removeItem('postwave_auth_token');
    setToken(null);
    setUser(null);
    try {
      await signOut(auth);
    } catch {
      // Ignore if not signed in via Firebase
    }
  };

  return (
    <AuthContext.Provider value={{ user, token, loading, authReady, signin, signup, signInWithGoogle, logout }}>
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => useContext(AuthContext);
