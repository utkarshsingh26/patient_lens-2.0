import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import Dashboard from './features/dashboard/Dashboard';
import PatientWorkspace from './features/patient/PatientWorkspace';
import PatientTimeline from './features/patient/PatientTimeline';
import { neonAuth, startDemo } from './auth';
import './styles.css';

function Login({ onLogin, onDemoLogin }) {
  const [introComplete, setIntroComplete] = useState(false);
  const [notice, setNotice] = useState('');
  const [mode, setMode] = useState('login');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => setIntroComplete(true), 2000);
    return () => window.clearTimeout(timer);
  }, []);

  async function handleLogin(event) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const email = fields.get('email').trim();
    const password = fields.get('password');
    if (mode === 'login' && !email && !password) {
      setBusy(true);
      setNotice('');
      try {
        await startDemo();
        onDemoLogin();
      } catch {
        setNotice('Could not start the demo. Check that the backend is running.');
      } finally {
        setBusy(false);
      }
      return;
    }
    if (!email || !password) {
      setNotice('Enter both email and password to sign in.');
      return;
    }
    setBusy(true);
    setNotice('');
    try {
      const { adapter } = await neonAuth();
      const result = mode === 'signup'
        ? await adapter.signUp.email({ name: fields.get('name'), email, password })
        : await adapter.signIn.email({ email, password });
      if (result.error) throw new Error(result.error.message || 'Sign-in failed.');
      const session = await adapter.getSession();
      if (session.data?.user) onLogin(session.data.user);
      else setNotice('Check your email to finish setting up your account.');
    } catch (error) {
      setNotice(error.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-page" data-ready={introComplete}>
      <div className="login-layout">
        <div className="intro-dots" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <header className="brand">
          <h1>Patient<span>Lens</span></h1>
        </header>

        <section className="login-card" aria-labelledby="login-title" inert={!introComplete}>
          <h2 id="login-title">{mode === 'signup' ? 'Sign Up' : 'Log in'}</h2>
          <form onSubmit={handleLogin}>
            {mode === 'signup' && (
              <label className="field">Name<input name="name" autoComplete="name" required /></label>
            )}
            <div className="field">
              <label htmlFor="email">Email</label>
              <input id="email" name="email" type="email" autoComplete="email" required={mode === 'signup'} />
            </div>
            <div className="field">
              <label htmlFor="password">Password</label>
              <input id="password" name="password" type="password" autoComplete={mode === 'signup' ? 'new-password' : 'current-password'} required={mode === 'signup'} />
            </div>
            <button className="login-button" type="submit" disabled={busy}>{mode === 'signup' ? 'Sign Up' : 'Log in'}</button>
          </form>
          <div className="account-actions">
            <button type="button" disabled={busy} onClick={() => { setMode(mode === 'login' ? 'signup' : 'login'); setNotice(''); }}>
              {mode === 'login' ? 'Sign Up' : 'Log in'}
            </button>
            <button type="button" onClick={() => setNotice('Password reset is not available yet.')}>Forgot Password</button>
          </div>
          <p className="notice" role="status">{notice}</p>
        </section>
      </div>
    </main>
  );
}

function App() {
  const [user, setUser] = useState(null);
  const [demo, setDemo] = useState(false);
  const [route, setRoute] = useState(window.location.hash);

  useEffect(() => {
    const handleRoute = () => setRoute(window.location.hash);
    window.addEventListener('hashchange', handleRoute);
    return () => window.removeEventListener('hashchange', handleRoute);
  }, []);

  useEffect(() => {
    let active = true;
    neonAuth().then(({ adapter }) => adapter.getSession()).then(({ data }) => {
      if (active && data?.user) setUser(data.user);
    }).catch(() => {});
    return () => { active = false; };
  }, []);

  if (!user && !demo) return <Login onLogin={setUser} onDemoLogin={() => setDemo(true)} />;

  const [, patientId, timeline] = route.match(/^#\/patients\/(\d+)(\/timeline)?$/) ?? [];
  return (
    <>
      <div hidden={Boolean(patientId)}><Dashboard /></div>
      {patientId && <div hidden={Boolean(timeline)}><PatientWorkspace key={patientId} patientId={patientId} /></div>}
      {timeline && <PatientTimeline key={patientId} patientId={patientId} />}
    </>
  );
}

createRoot(document.getElementById('root')).render(<App />);
