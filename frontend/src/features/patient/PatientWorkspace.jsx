import React, { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { patientApi } from '../../auth';
import PatientPortrait from './PatientPortrait';
import PatientReports from './PatientReports';
import ReportEvidence from './ReportEvidence';
import './workspace.css';

const AnatomyAvatar = lazy(() => import('./AnatomyAvatar'));

function PatientInformation({ patientId, setSex }) {
  const [patient, setPatient] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    patientApi(`/api/patients/${patientId}`, { signal: controller.signal })
      .then(async (response) => {
        if (response.status === 404) throw new Error('Patient not found.');
        if (!response.ok) throw new Error('Could not load patient information.');
        const details = await response.json();
        if (!controller.signal.aborted) {
          setPatient(details);
          setSex(details.sex);
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) setError(error.message);
      });
    return () => controller.abort();
  }, [patientId, setSex]);

  return (
    <section className="workspace-panel workspace-profile" aria-labelledby="patient-information">
      <h2 id="patient-information">Patient information</h2>
      {error && <p role="alert">{error}</p>}
      {!error && !patient && <p role="status">Loading patient information…</p>}
      {patient && (
        <>
          <div className="patient-identity">
            <PatientPortrait patient={patient} />
            <div>
              <h3>{patient.name}</h3>
              <p>{patient.age} years · {patient.sex}</p>
            </div>
          </div>
          <dl className="workspace-patient-details">
            <div><dt>Email</dt><dd>{patient.email}</dd></div>
            <div><dt>Phone number</dt><dd>{patient.phone_number}</dd></div>
            <div><dt>Assigned doctor</dt><dd>{patient.assigned_doctor}</dd></div>
          </dl>
        </>
      )}
    </section>
  );
}

function PatientChat({ patientId, setReview }) {
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [historyStatus, setHistoryStatus] = useState('loading');
  const [historyAttempt, setHistoryAttempt] = useState(0);
  const history = useRef(null);
  const reviewRequest = useRef(null);

  useEffect(() => () => reviewRequest.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    setHistoryStatus('loading');
    patientApi(`/api/patients/${patientId}/chat`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error();
        const { chat_history: turns } = await response.json();
        if (controller.signal.aborted) return;
        setMessages(turns.flatMap(({ user, system, rating }) => [
          { role: 'user', text: user },
          { role: 'assistant', text: system, rating: Number.isInteger(rating?.score)
            ? { status: 'scored', score: rating.score, reason: rating.reason } : undefined },
        ]));
        setHistoryStatus('ready');
      })
      .catch(() => {
        if (!controller.signal.aborted) setHistoryStatus('error');
      });
    return () => controller.abort();
  }, [patientId, historyAttempt]);

  useEffect(() => {
    history.current.scrollTop = history.current.scrollHeight;
  }, [messages, pending]);

  async function checkAnswer(reviewId, intent, controller) {
    const { signal } = controller;
    const path = `/api/patients/${patientId}/chat/reviews/${reviewId}`;
    setReview({
      findingsStatus: intent === 'vertical' ? 'checking' : 'empty',
      evidenceStatus: intent === 'vertical' ? 'checking' : 'empty',
    });

    function update(changes) {
      if (!signal.aborted) setReview((current) => ({ ...current, ...changes }));
    }

    function updateRating(rating) {
      if (!signal.aborted) setMessages((current) => current.map((message) =>
        message.reviewId === reviewId ? { ...message, rating } : message));
    }

    async function request(pathname) {
      const response = await patientApi(pathname, { method: 'POST', signal });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(typeof body?.detail === 'string' ? body.detail : 'Answer review unavailable.');
      }
      return response.json();
    }

    const rating = request(path).then(({ score, reason }) => {
      if (!Number.isInteger(score) || score < 0 || score > 100) throw new Error('Ollama returned an invalid score.');
      updateRating({ status: 'scored', score, reason });
    }).catch((failure) => updateRating({ status: 'unavailable', reason: failure.message }));

    const findings = intent === 'vertical' && request(`${path}/findings`).then(({ organ_findings }) => {
      update({ findingsStatus: Object.keys(organ_findings ?? {}).length ? 'ready' : 'empty',
        organFindings: organ_findings });
    }).catch(() => update({ findingsStatus: 'unavailable' }));
    const evidence = intent === 'vertical' && request(`${path}/evidence`).then(({ chunk_ids }) => {
      update({ evidenceStatus: chunk_ids.length ? 'ready' : 'empty', highlightedIds: chunk_ids });
    }).catch(() => update({ evidenceStatus: 'unavailable' }));
    await Promise.all([rating, findings, evidence]);
  }

  async function send(event) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || pending || historyStatus !== 'ready') return;
    reviewRequest.current?.abort();
    const controller = new AbortController();
    reviewRequest.current = controller;
    setReview({ evidenceStatus: 'waiting' });
    setMessages((current) => [
      ...current.map((entry) => entry.rating?.status === 'checking'
        ? { ...entry, rating: { status: 'unavailable' } } : entry),
      { role: 'user', text: message },
    ]);
    setDraft('');
    setPending(true);
    setError('');
    try {
      const response = await patientApi(`/api/patients/${patientId}/chat`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: message }),
        signal: controller.signal,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not get an answer.');
      setMessages((current) => [...current, {
        role: 'assistant', text: result.answer, intent: result.intent,
        reviewId: result.review_id, rating: { status: 'checking' },
      }]);
      void checkAnswer(result.review_id, result.intent, controller);
    } catch (failure) {
      if (controller.signal.aborted) return;
      setReview({ evidenceStatus: 'unavailable' });
      setMessages((current) => current.slice(0, -1));
      setError(failure instanceof SyntaxError || failure instanceof TypeError ? 'Could not reach patient chat.' : failure.message);
      setDraft(message);
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="workspace-panel workspace-chat" aria-labelledby="patient-chat">
      <h2 id="patient-chat">Patient chat</h2>
      <div className="workspace-chat-history" ref={history} role="log" aria-label="Chat history" tabIndex={0}>
        {historyStatus === 'loading' && <p className="workspace-chat-empty" role="status">Loading saved messages…</p>}
        {historyStatus === 'error' && (
          <div className="workspace-chat-empty">
            <p role="alert">Could not load saved messages.</p>
            <button type="button" onClick={() => setHistoryAttempt((attempt) => attempt + 1)}>Retry</button>
          </div>
        )}
        {historyStatus === 'ready' && messages.length === 0 && <p className="workspace-chat-empty">No messages yet.</p>}
        {messages.map(({ role, text, intent, rating }, index) => (
          <div className={`workspace-chat-message workspace-chat-message--${role}`} key={index}>
            {rating && (
              <div className="workspace-inline-review" role="status" aria-atomic="true">
                {rating.status === 'scored' ? (
                  <>
                    <strong className={`workspace-review-score workspace-review-score--${rating.score >= 85 ? 'green' : rating.score >= 50 ? 'orange' : 'red'}`}>{rating.score}%</strong>
                    <span className="workspace-review-status">Ollama self-rating</span>
                    <p className="workspace-review-reason">{rating.reason}</p>
                  </>
                ) : <p className="workspace-review-status">{rating.status === 'checking'
                  ? 'Checking the answer…' : rating.reason || 'Answer score unavailable.'}</p>}
              </div>
            )}
            <span className="workspace-visually-hidden">{role === 'user' ? 'You: ' : 'Assistant: '}</span>{text}
            {intent && <span className="workspace-chat-intent">Intent: {intent}</span>}
          </div>
        ))}
        {pending && <p role="status" className="workspace-chat-note">Ollama is preparing a reply…</p>}
      </div>
      <form className="workspace-chat-form" onSubmit={send}>
        <label className="workspace-visually-hidden" htmlFor="workspace-chat-message">Message</label>
        <textarea id="workspace-chat-message" rows={2} value={draft} maxLength={2000} disabled={pending || historyStatus !== 'ready'} placeholder="Ask about this patient"
          onChange={(event) => setDraft(event.target.value)} />
        <button type="submit" disabled={pending || historyStatus !== 'ready' || !draft.trim()}>Send</button>
      </form>
      {error && <p className="workspace-chat-note" role="alert">{error}</p>}
    </section>
  );
}

function ResizablePatientPanels({ children }) {
  const container = useRef(null);
  const [checkerShare, setCheckerShare] = useState(42);
  const minimum = 24;
  const maximum = 76;

  function resize(share) {
    setCheckerShare(Math.max(minimum, Math.min(maximum, Math.round(share))));
  }

  function drag(event) {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    const bounds = container.current.getBoundingClientRect();
    const dividerHeight = event.currentTarget.offsetHeight;
    if (bounds.height <= dividerHeight) return;
    resize(100 * (event.clientY - bounds.top - dividerHeight / 2) / (bounds.height - dividerHeight));
  }

  function resizeWithKeyboard(event) {
    const sizes = { ArrowUp: checkerShare - 4, ArrowDown: checkerShare + 4, Home: minimum, End: maximum };
    if (!Object.hasOwn(sizes, event.key)) return;
    event.preventDefault();
    resize(sizes[event.key]);
  }

  return (
    <div ref={container} className="workspace-right"
      style={{ '--checker-share': `${checkerShare}fr`, '--avatar-share': `${100 - checkerShare}fr` }}>
      {children[0]}
      <div className="workspace-panel-divider" role="separator" tabIndex={0}
        aria-label="Resize hallucination checker and 3D avatar" aria-orientation="horizontal"
        aria-valuemin={minimum} aria-valuemax={maximum} aria-valuenow={checkerShare}
        onPointerDown={(event) => {
          if (event.button !== 0) return;
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={drag} onKeyDown={resizeWithKeyboard} />
      {children[1]}
    </div>
  );
}

export default function PatientWorkspace({ patientId }) {
  const heading = useRef(null);
  const [sex, setSex] = useState(null);
  const [review, setReview] = useState({});
  useEffect(() => { heading.current?.focus(); }, []);

  return (
    <main className="dashboard patient-workspace">
      <div className="dashboard-content">
        <header className="dashboard-header workspace-header">
          <div>
            <a href="#/" className="workspace-back">← Patients</a>
            <h1 ref={heading} tabIndex={-1}>Patient workspace</h1>
          </div>
          <p className="dashboard-wordmark">Patient<span>Lens</span></p>
        </header>
        <div className="workspace-grid">
          <div className="workspace-sidebar">
            <PatientInformation patientId={patientId} setSex={setSex} />
            <PatientReports patientId={patientId} />
          </div>
          <PatientChat patientId={patientId} setReview={setReview} />
          <ResizablePatientPanels>
            <ReportEvidence patientId={patientId} evidenceStatus={review.evidenceStatus}
              highlightedIds={review.highlightedIds} />
            <section className="workspace-panel workspace-avatar" aria-labelledby="patient-avatar">
              <h2 id="patient-avatar">3D avatar</h2>
              <Suspense fallback={<div className="workspace-avatar-view" role="status">Loading anatomy…</div>}>
                <AnatomyAvatar patientId={patientId} sex={sex} findings={review.organFindings}
                  findingsStatus={review.findingsStatus} />
              </Suspense>
            </section>
          </ResizablePatientPanels>
        </div>
      </div>
      <a className="workspace-timeline-link" href={`#/patients/${patientId}/timeline`}>Timeline</a>
    </main>
  );
}
