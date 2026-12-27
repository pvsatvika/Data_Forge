import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { authClient, clearCachedAuthToken, isAuthConfigured } from '../services/auth';

export interface AuthUser {
  id: string;
  email: string;
  name?: string | null;
  emailVerified?: boolean;
}

export interface AuthSession {
  id?: string;
  userId?: string;
  expiresAt?: string | Date;
}

interface AuthContextType {
  user: AuthUser | null;
  session: AuthSession | null;
  loading: boolean;
  refreshSession: (force?: boolean) => Promise<void>;
  logout: () => Promise<void>;
  formatAuthError: (error: unknown) => string;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

function mapUser(raw: any): AuthUser | null {
  if (!raw || !raw.id) return null;
  return {
    id: String(raw.id),
    email: String(raw.email || ''),
    name: raw.name ?? null,
    emailVerified: Boolean(raw.emailVerified),
  };
}

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [session, setSession] = useState<AuthSession | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  const refreshSession = useCallback(async (force = false) => {
    if (!isAuthConfigured) {
      setUser(null);
      setSession(null);
      setLoading(false);
      return;
    }

    try {
      const result = force
        ? await authClient.getSession({
            fetchOptions: {
              credentials: 'include',
              headers: { 'X-Force-Fetch': '1' },
            },
          } as any)
        : await authClient.getSession();
      const data = result?.data;
      if (data?.session && data?.user) {
        setSession(data.session as AuthSession);
        setUser(mapUser(data.user));
      } else {
        clearCachedAuthToken();
        setSession(null);
        setUser(null);
      }
    } catch {
      clearCachedAuthToken();
      setSession(null);
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  const logout = useCallback(async () => {
    try {
      if (isAuthConfigured) {
        await authClient.signOut();
      }
    } finally {
      clearCachedAuthToken();
      setUser(null);
      setSession(null);
    }
  }, []);

  const formatAuthError = useCallback((error: unknown): string => {
    if (!error) return '';
    const errObj = error as { message?: string; code?: string; statusText?: string };
    const rawMsg = errObj.message || errObj.statusText || String(error);
    const message = rawMsg.toLowerCase();

    if (!isAuthConfigured) {
      return 'Authentication service is not configured. Please set VITE_NEON_AUTH_URL.';
    }
    if (message.includes('invalid email or password') || message.includes('invalid credentials') || message.includes('invalid_email_or_password')) {
      return 'Invalid email or password. Please verify your credentials and try again.';
    }
    if (message.includes('email not verified') || message.includes('email_not_verified')) {
      return 'Your email address has not been verified yet. Please enter the verification code sent to your inbox.';
    }
    if (message.includes('user already exists') || message.includes('already registered')) {
      return 'An account with this email address already exists. Try signing in instead.';
    }
    if (message.includes('invalid otp') || message.includes('invalid_otp')) {
      return 'Invalid verification code. Please check the 6-digit code and try again.';
    }
    if (message.includes('otp expired') || message.includes('otp_expired')) {
      return 'Verification code has expired. Please request a new code.';
    }
    if (message.includes('password') && (message.includes('short') || message.includes('length'))) {
      return 'Password must meet the minimum length requirement (at least 8 characters recommended).';
    }
    if (message.includes('too many') || message.includes('rate limit')) {
      return 'Too many authentication attempts. Please wait a moment and try again.';
    }
    if (message.includes('failed to fetch') || message.includes('networkerror')) {
      return 'Unable to reach Neon Auth service. Please check your connection and try again.';
    }

    return rawMsg || 'An unexpected error occurred during authentication. Please try again.';
  }, []);

  return (
    <AuthContext.Provider value={{ user, session, loading, refreshSession, logout, formatAuthError }}>
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
