import { useEffect, useState } from 'react'
import { Navigate, Outlet } from 'react-router-dom'
import axios from 'axios'
import { useAuthStore } from '@/store/authStore'
import { refreshAccessToken } from '@/api/client'

const BASE_URL = import.meta.env.VITE_API_BASE_URL || ''

export default function ProtectedRoute() {
  const { user, accessToken, updateUser, logout } = useAuthStore()
  const [checking, setChecking] = useState(!accessToken && !!user)

  useEffect(() => {
    if (!accessToken && user) {
      // User profile is in localStorage but access token is missing (page reload).
      // Attempt a silent refresh using the httpOnly refresh cookie.
      //
      // React 18 StrictMode double-invokes effects in development (mount → cleanup
      // → remount). Aborting the first request is not enough: it may already have
      // reached the server and rotated the refresh token, while the browser drops
      // its new cookie. refreshAccessToken() shares one in-flight request, so the
      // remounted effect waits for the same refresh; the cleanup only stops the
      // superseded effect from acting on the result.
      let cancelled = false

      refreshAccessToken()
        .then(async (token) => {
          // The cached profile (role, name, language) dates from the last login;
          // refresh it so a role change by an admin shows up after a reload.
          try {
            const me = await axios.get(`${BASE_URL}/api/v1/auth/me`, {
              headers: { Authorization: `Bearer ${token}` },
            })
            if (cancelled) return
            const { id, email, full_name, role, team_id, preferred_language, preferred_theme, is_active } = me.data
            updateUser({ id, email, full_name, role, team_id, preferred_language, preferred_theme, is_active })
          } catch {
            // Non-fatal: keep the cached profile; the backend enforces roles anyway.
          }
          if (!cancelled) setChecking(false)
        })
        .catch(() => {
          if (cancelled) return
          logout()
          setChecking(false)
        })

      return () => { cancelled = true }
    }
    // If user is already authenticated (accessToken present) or fully logged out
    // (no user), nothing to do — the render path below handles it.
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  if (checking) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-white dark:bg-gray-950">
        <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-primary-500" />
      </div>
    )
  }

  if (!user || !accessToken) {
    return <Navigate to="/login" replace />
  }

  return <Outlet />
}
