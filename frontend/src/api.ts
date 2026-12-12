const configuredApiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim()

if (import.meta.env.PROD && !configuredApiBaseUrl) {
  throw new Error('VITE_API_BASE_URL is required for production builds.')
}

const apiBaseUrl = configuredApiBaseUrl?.replace(/\/+$/, '') ?? ''

export function apiUrl(path: string): string {
  if (!path.startsWith('/')) {
    throw new Error('API paths must start with /.')
  }

  return `${apiBaseUrl}${path}`
}
