import React, { useId, useRef, useState } from 'react';
import { patientApi } from '../../auth';
import { uploadPatientFiles } from './uploadPatientFiles';

export default function EditPatient({ patient, onEdit }) {
  const titleId = useId();
  const dialog = useRef(null);
  const pictureInput = useRef(null);
  const reportInput = useRef(null);
  const scanInput = useRef(null);
  const original = useRef(null);
  const [draft, setDraft] = useState({ email: '', phone_number: '' });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  function openEditor() {
    const details = { email: patient.email ?? '', phone_number: patient.phone_number ?? '' };
    original.current = details;
    setDraft(details);
    pictureInput.current.value = '';
    reportInput.current.value = '';
    scanInput.current.value = '';
    setError('');
    dialog.current.showModal();
  }

  async function handleSubmit(event) {
    event.preventDefault();
    const changes = {};
    for (const field of ['email', 'phone_number']) {
      const value = draft[field].trim();
      if (value !== original.current[field]) changes[field] = value;
    }
    const detailsChanged = Object.keys(changes).length > 0;
    const picture = pictureInput.current.files[0];
    const reports = Array.from(reportInput.current.files);
    const scans = Array.from(scanInput.current.files);
    if (!detailsChanged && !picture && !reports.length && !scans.length) {
      setError('Please select one or more things to edit.');
      return;
    }

    setError('');
    setSaving(true);
    const path = `/api/patients/${patient.id}`;
    const tasks = [];
    if (detailsChanged) {
      tasks.push(patientApi(path, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(changes),
      }).then(async (response) => {
        if (!response.ok) throw new Error('Could not save the contact details.');
        const savedDetails = await response.json();
        original.current = savedDetails;
        setDraft(savedDetails);
        onEdit(patient.id, savedDetails);
      }));
    }
    if (picture) {
      const body = new FormData();
      body.append('file', picture);
      tasks.push(patientApi(`${path}/profile-picture`, { method: 'PUT', body }).then((response) => {
        if (response.status === 415) throw new Error('Select a valid profile picture.');
        if (response.status === 413) throw new Error('The profile picture must be no larger than 20 MB.');
        if (!response.ok) throw new Error('Could not replace the profile picture.');
        pictureInput.current.value = '';
        onEdit(patient.id, { pictureRevision: Date.now() });
      }));
    }
    for (const [kind, files, input] of [
      ['reports', reports, reportInput.current],
      ['scans', scans, scanInput.current],
    ]) {
      if (!files.length) continue;
      tasks.push(uploadPatientFiles(`${path}/${kind}`, 'files', files).then(({ failedCount, message }) => {
        const savedCount = files.length - failedCount;
        if (savedCount > 0) {
          input.value = '';
          onEdit(patient.id, {});
        }
        if (failedCount > 0 && savedCount > 0) {
          throw new Error(`Uploaded ${savedCount} of ${files.length} ${kind}. Select only the remaining files to retry.`);
        }
        if (failedCount > 0) throw new Error(message || `Could not upload ${kind}.`);
      }));
    }

    const results = await Promise.allSettled(tasks);
    const failures = results.filter((result) => result.status === 'rejected');
    setSaving(false);
    if (failures.length) {
      setError(failures.map(({ reason }) => reason instanceof TypeError
        ? 'Could not reach the patient service.' : reason.message).join(' '));
      return;
    }
    dialog.current.close();
  }

  return (
    <>
      <button
        type="button"
        className="edit-patient-trigger"
        aria-label={`Edit ${patient.name}`}
        aria-haspopup="dialog"
        title="Edit patient"
        onClick={openEditor}
      >
        <span aria-hidden="true">✎</span>
      </button>
      <dialog
        ref={dialog}
        className="add-patient-dialog"
        aria-labelledby={titleId}
        onCancel={(event) => { if (saving) event.preventDefault(); }}
      >
        <h2 id={titleId}>Edit {patient.name}</h2>
        <form className="edit-patient-form" onSubmit={handleSubmit}>
          <label className="field">
            Email
            <input type="email" value={draft.email} required disabled={saving}
              onChange={(event) => setDraft({ ...draft, email: event.target.value })} />
          </label>
          <label className="field">
            Phone Number
            <input type="tel" value={draft.phone_number} required maxLength={20} pattern=".*\S.*" disabled={saving}
              onChange={(event) => setDraft({ ...draft, phone_number: event.target.value })} />
          </label>
          <label className="field">
            Replace profile picture
            <input ref={pictureInput} type="file" disabled={saving}
              accept=".jpg,.jpeg,.png,.gif,.webp,.avif,.bmp,.tif,.tiff,.ico,.heic,.heif" />
          </label>
          <label className="field">
            Upload reports (optional)
            <input ref={reportInput} type="file" accept=".pdf,.docx" multiple disabled={saving} />
          </label>
          <label className="field">
            Upload scans (optional)
            <input ref={scanInput} type="file" accept=".pdf" multiple disabled={saving} />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="add-patient-actions">
            <button type="button" disabled={saving} onClick={() => dialog.current.close()}>Cancel</button>
            <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Edit Patient'}</button>
          </div>
        </form>
      </dialog>
    </>
  );
}
