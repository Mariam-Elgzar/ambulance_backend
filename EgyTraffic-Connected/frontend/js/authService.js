import { API_CONFIG } from "./config.js";
import { storageGet, storageSet, storageRemove } from "./utils.js";

export const AUTH_API = {
  get baseUrl() {
    return API_CONFIG.baseUrl;
  },
  loginPath: "/auth/login",
  refreshPath: "/auth/refresh",
  mePath: "/auth/me",
  timeoutMs: API_CONFIG.timeoutMs,
};

const SESSION_KEY = "egytraffic.session.v1";

export function getSession() {
  try {
    const raw = storageGet(SESSION_KEY);
    const session = raw ? JSON.parse(raw) : null;
    return session?.token && session?.user ? session : null;
  } catch {
    return null;
  }
}

export function logout() {
  storageRemove(SESSION_KEY);
}

function saveSession(session) {
  storageSet(SESSION_KEY, JSON.stringify(session));
  return session;
}

async function getErrorMessage(response) {
  const data = await response.json().catch(() => null);
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail)) return "Please check the information you entered.";
  return "Sign in failed. Please check your email and password.";
}

async function loginWithBackend({ email, password }) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), AUTH_API.timeoutMs);

  try {
    const loginResponse = await fetch(`${AUTH_API.baseUrl}${AUTH_API.loginPath}`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({ username: email, password }),
      signal: controller.signal,
    });

    if (!loginResponse.ok) {
      throw new Error(await getErrorMessage(loginResponse));
    }

    const loginData = await loginResponse.json();
    const token = loginData.access_token;
    if (!token) {
      throw new Error("The server did not return a login token.");
    }

    const userResponse = await fetch(`${AUTH_API.baseUrl}${AUTH_API.mePath}`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
    });

    if (!userResponse.ok) {
      throw new Error("Could not load your account information.");
    }

    const userData = await userResponse.json();

    return saveSession({
      token,
      refreshToken: loginData.refresh_token || null,
      user: {
        id: userData.id,
        name: userData.full_name || userData.email,
        email: userData.email,
        role: userData.role,
      },
      signedInAt: new Date().toISOString(),
    });
  } catch (error) {
    if (error.name === "AbortError") {
      throw new Error("The server took too long to answer. Try again.");
    }
    if (error instanceof TypeError) {
      throw new Error("Cannot reach the backend. Check that it is running.");
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export function login(credentials) {
  if (!credentials?.email || !credentials?.password) {
    return Promise.reject(new Error("Enter your email and password."));
  }
  return loginWithBackend(credentials);
}

export function getDemoCredentials() {
  return null;
}
