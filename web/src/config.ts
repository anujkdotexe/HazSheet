/** Application configuration. Same-origin by default; overridable only via build-time env. */
export const APP_CONFIG = {
  apiBaseUrl: (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/+$/, ""),
} as const;
