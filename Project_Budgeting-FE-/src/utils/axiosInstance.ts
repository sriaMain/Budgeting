import axios, { type AxiosError, type InternalAxiosRequestConfig } from "axios";
import store from "../store/store";
import { API_BASE_URL } from "./apiConfig";

// Per-request options read by the response interceptor below.
declare module "axios" {
  interface AxiosRequestConfig {
    /** Don't try a token refresh / redirect to login when this request gets 401. */
    skipAuthRedirect?: boolean;
  }
}

type RetriableConfig = InternalAxiosRequestConfig & { _retry?: boolean };

export interface RefreshResponse {
  access_token: string;
  is_authenticated: boolean;
  username?: string;
  email?: string;
  role?: string | null;
  roles?: string[];
}

/** Used only for the refresh call itself (no interceptors -> no refresh loops). */
export const axiosRefresh = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
});

const axiosInstance = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
});

// ---------------------------------------------------------------------------
// Session hint. The refresh token is an httpOnly cookie that JS cannot see, so
// this non-secret flag remembers "this browser logged in and has not logged
// out". Without it, every first visit would call /accounts/refresh/ and get a
// 401 before the user has even logged in.
// ---------------------------------------------------------------------------
const SESSION_HINT_KEY = "pb_has_session";

export const markSessionActive = () => {
  try { localStorage.setItem(SESSION_HINT_KEY, "1"); } catch { /* storage disabled */ }
};

export const clearSessionHint = () => {
  try { localStorage.removeItem(SESSION_HINT_KEY); } catch { /* storage disabled */ }
};

export const hasSessionHint = () => {
  try { return localStorage.getItem(SESSION_HINT_KEY) === "1"; } catch { return false; }
};

// ---------------------------------------------------------------------------
// Single-flight refresh: when several requests get 401 at once (the dashboard
// fires ~6 calls together) they all wait for ONE refresh call.
// ---------------------------------------------------------------------------
let refreshInFlight: Promise<RefreshResponse> | null = null;

export const refreshSession = (): Promise<RefreshResponse> => {
  if (!refreshInFlight) {
    refreshInFlight = axiosRefresh
      .post<RefreshResponse>("/accounts/refresh/")
      .then((response) => {
        markSessionActive();
        return response.data;
      })
      .catch((error) => {
        // 401 = no / expired / revoked refresh token: the session is over.
        if (error?.response?.status === 401) clearSessionHint();
        throw error;
      })
      .finally(() => {
        refreshInFlight = null;
      });
  }
  return refreshInFlight;
};

/** Clear local auth state and go to the login screen (once, no reload loop). */
export const endSession = () => {
  clearSessionHint();
  store.dispatch({ type: "auth/logoutSuccess" });
  if (window.location.pathname !== "/") {
    window.location.assign("/");
  }
};

const AUTH_ENDPOINTS = ["accounts/login/", "accounts/refresh/", "accounts/logout/"];
const isAuthEndpoint = (url?: string) => !!url && AUTH_ENDPOINTS.some((path) => url.includes(path));

axiosInstance.interceptors.request.use((config) => {
  const token = store.getState().auth.accessToken;

  // Never log the token (or request bodies) - they end up in shared browser consoles / screenshots.
  if (token) {
    config.headers["Authorization"] = `Bearer ${token}`;
  }

  return config;
});

axiosInstance.interceptors.response.use(
  (response) => response,

  async (error: AxiosError) => {
    const originalRequest = error.config as RetriableConfig | undefined;

    if (
      !originalRequest ||
      originalRequest.skipAuthRedirect ||
      error.response?.status !== 401 ||
      originalRequest._retry ||
      // A 401 from login means wrong credentials; from refresh/logout it must not recurse.
      isAuthEndpoint(originalRequest.url)
    ) {
      return Promise.reject(error);
    }

    // No session in this browser -> nothing to refresh.
    if (!hasSessionHint()) {
      endSession();
      return Promise.reject(error);
    }

    originalRequest._retry = true;

    try {
      const data = await refreshSession();
      store.dispatch({
        type: "auth/setAccessToken",
        payload: { accessToken: data.access_token },
      });
      originalRequest.headers["Authorization"] = `Bearer ${data.access_token}`;
      return axiosInstance(originalRequest);
    } catch (refreshError) {
      endSession();
      return Promise.reject(refreshError);
    }
  }
);

export default axiosInstance;
