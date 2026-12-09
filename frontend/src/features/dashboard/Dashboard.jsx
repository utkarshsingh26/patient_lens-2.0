import React, { useEffect, useRef, useState } from 'react';
import AddPatient from './AddPatient';
import EditPatient from './EditPatient';
import { patientApi } from '../../auth';
import './dashboard.css';

function PatientCard({ patient, onEdit }) {
  const { id, name, age, sex, pictureRevision } = patient;
  const [imageUrl, setImageUrl] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    let url;
    setImageUrl('');
    patientApi(`/api/patients/${id}/profile-picture`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) return;
        const picture = await response.blob();
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(picture);
        setImageUrl(url);
      })
      .catch(() => {});
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, pictureRevision]);

  return (
    <article className="patient-card">
      <div className="patient-identity">
        <div className="patient-portrait" aria-hidden="true">
          {imageUrl
            ? <img src={imageUrl} alt="" onError={() => setImageUrl('')} />
            : name.split(' ').slice(0, 2).map((part) => part[0]).join('')}
        </div>
        <h3>{name}</h3>
        <p>{age} years · {sex}</p>
      </div>
      <dl className="patient-details">
        <div>
          <dt>Last visit</dt>
          <dd />
        </div>
        <div>
          <dt>System summary</dt>
          <dd />
        </div>
      </dl>
      <EditPatient patient={patient} onEdit={onEdit} />
    </article>
  );
}

export default function Dashboard() {
  const [patients, setPatients] = useState(null);
  const [notice, setNotice] = useState('');
  const [showWelcome, setShowWelcome] = useState(
    () => !window.matchMedia('(prefers-reduced-motion: reduce)').matches,
  );
  const heading = useRef(null);

  useEffect(() => {
    if (!showWelcome) heading.current?.focus();
  }, [showWelcome]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function refresh() {
      const response = await patientApi('/api/patients', { signal });
      if (!response.ok) throw new Error('Could not load patients.');
      const records = await response.json();
      if (!signal.aborted) setPatients((current) => {
        const revisions = new Map(current?.map(({ id, pictureRevision }) => [id, pictureRevision]));
        return records.map((record) => ({ ...record, pictureRevision: revisions.get(record.id) }));
      });
    }
    async function followPatients() {
      try {
        await refresh();
        while (!signal.aborted) {
          const response = await patientApi('/api/patients/events', { signal });
          if (!response.ok || !response.body) throw new Error('Live patient updates are unavailable.');
          let buffer = '';
          const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
          try {
            while (!signal.aborted) {
              const { value, done } = await reader.read();
              if (done) break;
              buffer += value;
              const events = buffer.split('\n\n');
              buffer = events.pop();
              if (events.includes('data: patients')) await refresh();
            }
          } finally {
            await reader.cancel().catch(() => {});
          }
          if (!signal.aborted) await new Promise((resolve) => setTimeout(resolve, 3000));
        }
      } catch (error) {
        if (!signal.aborted) setNotice(error.message);
      }
    }
    followPatients();
    return () => controller.abort();
  }, []);

  function addPatient(patient, failedUploads) {
    setPatients((current) => [
      { ...patient, pictureRevision: Date.now() },
      ...(current ?? []).filter((record) => record.id !== patient.id),
    ]);
    setNotice(failedUploads ? `Patient saved. ${failedUploads} file upload(s) failed.` : 'Patient saved.');
  }

  function editPatient(id, changes) {
    setPatients((current) => current?.map((patient) => patient.id === id ? { ...patient, ...changes } : patient));
    setNotice('Patient updated.');
  }

  return (
    <main className="dashboard">
      <div className="dashboard-content" inert={showWelcome}>
        <header className="dashboard-header">
          <h1 ref={heading} tabIndex={-1}>Welcome back, Dr. Singh</h1>
          <p className="dashboard-wordmark">Patient<span>Lens</span></p>
        </header>
        <section aria-labelledby="patients-heading">
          <div className="patient-list-heading">
            <h2 id="patients-heading">Patients</h2>
          </div>
          <p role="status">{notice}</p>
          {patients === null && !notice && <p role="status">Loading patients…</p>}
          {patients?.length === 0 && <p>No patients yet.</p>}
          <div className="patient-grid">
            {patients?.map((patient) => (
              <PatientCard key={patient.id} patient={patient} onEdit={editPatient} />
            ))}
          </div>
        </section>
        <AddPatient onAdd={addPatient} />
      </div>
      {showWelcome && (
        <div className="dashboard-welcome" onAnimationEnd={(event) => {
          if (event.target === event.currentTarget) setShowWelcome(false);
        }}>
          <p role="status">Welcome back, Dr. Singh!</p>
        </div>
      )}
    </main>
  );
}
