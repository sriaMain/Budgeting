import { createAsyncThunk } from "@reduxjs/toolkit";
import { hasSessionHint, refreshSession } from "../utils/axiosInstance";


interface   InitializeAuthResponse {
  isAuthenticated: boolean;
  userRole: "admin" | "user" | "manager";
  accessToken: string;
  username: string;
  email: string;
}

const normalizeRole = (backendRole: string): "admin" | "user" | "manager" => {
  const role = (backendRole || "").toLowerCase();
  if (role === "admin") return "admin";
  if (role === "project manager" || role === "manager") return "manager";
  return "user";
};

/**
 * Restore the session from the httpOnly refresh_token cookie (page load /
 * refresh). App and ProtectedRoute may both dispatch this at start-up; they
 * share one refresh request (refreshSession is single-flight).
 */
export const initializeAuth = createAsyncThunk<
  InitializeAuthResponse,   // SUCCESS return type
  void,                     // argument type (none)
  { rejectValue: string }   // ERROR return type
>(
  "auth/initializeAuth",
  async (_, thunkAPI) => {
    // Never logged in (or logged out) in this browser: skip the refresh call
    // instead of making one that can only answer 401.
    if (!hasSessionHint()) {
      return thunkAPI.rejectWithValue("Not logged in");
    }

    try {
      const data = await refreshSession();

      return {
        isAuthenticated: true,
        userRole: normalizeRole(data.role || ""),
        accessToken: data.access_token,
        username: data.username || '',
        email: data.email || '',
      };
    } catch {
      return thunkAPI.rejectWithValue(
        "Your session has expired. Please log in again."
      );
    }
  }
);
