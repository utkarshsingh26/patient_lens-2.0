import { createAuthClient } from '@neon/neon-js/auth';

let connection;
let demoToken;
let demoRefresh;

export function startDemo() {
  demoRefresh ??= fetch('/api/auth/demo', { method: 'POST' }).then(async (response) => {
    if (!response.ok) throw new Error('Could not start a local demo session.');
    ({ token: demoToken } = await response.json());
    return demoToken;
  }).finally(() => { demoRefresh = undefined; });
  return demoRefresh;
}

export function neonAuth() {
  connection ??= fetch('/api/auth/config').then(async (response) => {
    if (!response.ok) throw new Error('Sign-in service is unavailable.');
    const { url } = await response.json();
    return createAuthClient(url);
  }).catch((error) => {
    connection = undefined;
    throw error;
  });
  return connection;
}

export async function patientApi(path, options = {}) {
  const originalDemoToken = demoToken;
  const token = originalDemoToken || await (await neonAuth()).getJWTToken();
  if (!token) throw new Error('Sign in to continue.');
  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(path, { ...options, headers });
  if (response.status !== 401 || !originalDemoToken || options.signal?.aborted) return response;

  // FastAPI regenerates its demo signing key when the development server reloads.
  const renewed = demoToken === originalDemoToken ? await startDemo() : demoToken;
  headers.set('Authorization', `Bearer ${renewed}`);
  return fetch(path, { ...options, headers });
}
