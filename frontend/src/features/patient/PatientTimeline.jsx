import React, { lazy, Suspense, useEffect, useRef, useState } from 'react';
import { patientApi } from '../../auth';
import './workspace.css';

const AnatomyAvatar = lazy(() => import('./AnatomyAvatar'));
const savedDate = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/Phoenix',
});

function TimelineCard({ snapshot }) {
  const card = useRef(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting), {
      root: card.current.parentElement,
    });
    observer.observe(card.current);
    return () => observer.disconnect();
  }, []);

  return (
    <li className="timeline-card" ref={card}>
      <div className="workspace-panel timeline-avatar-frame">
        {visible && (
          <Suspense fallback={<div className="workspace-avatar-view" role="status">Loading anatomy…</div>}>
            <AnatomyAvatar snapshot={snapshot} />
          </Suspense>
        )}
      </div>
      <time dateTime={snapshot.created_at}>{savedDate.format(new Date(snapshot.created_at))}</time>
    </li>
  );
}

export default function PatientTimeline({ patientId }) {
  const heading = useRef(null);
  const [snapshots, setSnapshots] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    heading.current?.focus();
    const controller = new AbortController();
    patientApi(`/api/patients/${patientId}/avatar-snapshots`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error();
        return response.json();
      })
      .then((data) => {
        if (!controller.signal.aborted) {
          setSnapshots(data.sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at)));
        }
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [patientId]);

  return (
    <main className="dashboard patient-timeline">
      <div className="dashboard-content">
        <header className="dashboard-header workspace-header">
          <div>
            <a className="workspace-back" href={`#/patients/${patientId}`}>← Patient workspace</a>
            <h1 ref={heading} tabIndex={-1}>Avatar timeline</h1>
          </div>
          <p className="dashboard-wordmark">Patient<span>Lens</span></p>
        </header>
        {failed && <p role="alert">Could not load the avatar timeline.</p>}
        {!failed && !snapshots && <p role="status">Loading saved avatars…</p>}
        {snapshots?.length === 0 && <p>Save an avatar from the patient workspace to start the timeline.</p>}
        {snapshots?.length > 0 && (
          <ul className="timeline-track" aria-label="Saved avatars" tabIndex={0}>
            {snapshots.map((snapshot) => <TimelineCard key={snapshot.id} snapshot={snapshot} />)}
          </ul>
        )}
      </div>
    </main>
  );
}
