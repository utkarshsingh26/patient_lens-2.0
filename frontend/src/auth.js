import { createAuthClient } from '@neon/neon-js/auth';

let connection;
let demoToken;

export async function startDemo() {
  const response = await fetch('/api/auth/demo', { method: 'POST' });
  if (!response.ok) throw new Error('Could not start a local demo session.');
  ({ token: demoToken } = await response.json());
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
  const token = demoToken || await (await neonAuth()).getJWTToken();
  if (!token) throw new Error('Sign in to continue.');
  const headers = new Headers(options.headers);
  headers.set('Authorization', `Bearer ${token}`);
  return fetch(path, { ...options, headers });
}
