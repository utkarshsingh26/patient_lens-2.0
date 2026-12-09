import React, { useEffect, useRef, useState } from 'react';
import { patientApi } from '../../auth';
import { uploadPatientFiles } from './uploadPatientFiles';

export default function AddPatient({ onAdd }) {
  const dialog = useRef(null);
  const form = useRef(null);
  const preserveDraft = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [toast, setToast] = useState(null);

  useEffect(() => {
    if (!toast?.duration) return;
    const timeout = window.setTimeout(() => setToast(null), toast.duration);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  async function handleSubmit(event) {
    event.preventDefault();
    if (saving) return;
    const fields = new FormData(event.currentTarget);
    const patient = {
      first_name: fields.get('firstName').trim(),
      last_name: fields.get('lastName').trim(),
      age: Number(fields.get('age')),
      sex: fields.get('sex'),
      email: fields.get('email').trim(),
      phone_number: fields.get('phoneNumber').trim(),
      assigned_doctor: fields.get('assignedDoctor').trim(),
    };

    preserveDraft.current = true;
    dialog.current.close();
    setSaving(true);
    setError('');
    setToast({ message: 'Patient is being added' });

    function showSaveError(message) {
      setError(message);
      setToast({ message, duration: 5000 });
    }

    try {
      const response = await patientApi('/api/patients', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patient),
      });
      if (response.status === 401) {
        showSaveError('Your sign-in has expired. Reload the page and sign in again.');
        return;
      }
      if (response.status === 422) {
        showSaveError('Check the patient details and try again.');
        return;
      }
      if (response.status === 503) {
        showSaveError('The patient service is temporarily unavailable. Please try again.');
        return;
      }
      if (!response.ok) throw new Error('Patient save failed');

      const { id } = await response.json();
      const uploads = [];
      for (const kind of ['scans', 'reports']) {
        const files = fields.getAll(kind).filter((file) => file.name);
        if (files.length) uploads.push(uploadPatientFiles(`/api/patients/${id}/${kind}`, 'files', files));
      }
      const picture = fields.get('image');
      if (picture?.name) {
        uploads.push(uploadPatientFiles(`/api/patients/${id}/upload_profile_picture`, 'file', [picture]));
      }
      const results = await Promise.all(uploads);
      const failedUploads = results.reduce((total, result) => total + result.failedCount, 0);
      onAdd({ ...patient, id, name: `${patient.first_name} ${patient.last_name}` });
      preserveDraft.current = false;
      form.current.reset();
      setToast(failedUploads
        ? { message: `Patient saved. ${failedUploads} file upload(s) failed.`, duration: 5000 }
        : { message: 'Patient has been successfully added', duration: 1000 });
    } catch {
      showSaveError('Could not save the patient. Please try again.');
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <button
        className="add-patient-trigger"
        type="button"
        aria-label="Add Patient"
        aria-haspopup="dialog"
        aria-disabled={saving}
        onClick={() => {
          if (!saving) {
            preserveDraft.current = false;
            dialog.current.showModal();
          }
        }}
      >
        <span aria-hidden="true">+</span>
        <span className="add-patient-tooltip" aria-hidden="true">Add Patient</span>
      </button>
      <dialog
        className="add-patient-dialog"
        ref={dialog}
        aria-labelledby="add-patient-title"
        aria-describedby="add-patient-note"
        onCancel={(event) => { if (saving) event.preventDefault(); }}
        onClose={() => {
          if (preserveDraft.current) return;
          form.current.reset();
          setError('');
        }}
      >
        <h2 id="add-patient-title">Add Patient</h2>
        <p id="add-patient-note">All patient details are required. Optional uploads are stored privately and can be up to 20 MB per file.</p>
        <form ref={form} onSubmit={handleSubmit}>
          <div className="add-patient-fields">
            <label className="field">
              First Name
              <input name="firstName" autoComplete="off" required maxLength={100} pattern=".*\S.*" />
            </label>
            <label className="field">
              Last Name
              <input name="lastName" autoComplete="off" required maxLength={100} pattern=".*\S.*" />
            </label>
            <label className="field">
              Age
              <input name="age" type="number" min="0" max="2147483647" step="1" required />
            </label>
            <label className="field">
              Sex
              <select name="sex" defaultValue="" required>
                <option value="" disabled>Select sex</option>
                <option>Male</option>
                <option>Female</option>
              </select>
            </label>
            <label className="field">
              Email
              <input name="email" type="email" autoComplete="off" required />
            </label>
            <label className="field">
              Phone Number
              <input name="phoneNumber" type="tel" autoComplete="off" required maxLength={20} pattern=".*\S.*" />
            </label>
          </div>
          <label className="field">
            Assigned Doctor
            <input name="assignedDoctor" defaultValue="Utkarsh Singh" required maxLength={100} pattern=".*\S.*" />
          </label>
          <label className="field">
            Profile picture (optional, one file)
            <input name="image" type="file" accept=".jpg,.jpeg,.png,.gif,.webp,.avif,.bmp,.tif,.tiff,.ico,.heic,.heif" />
          </label>
          <label className="field">
            Upload scans (optional)
            <input name="scans" type="file" accept=".pdf" multiple />
          </label>
          <label className="field">
            Upload reports (optional)
            <input name="reports" type="file" accept=".pdf,.docx" multiple />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="add-patient-actions">
            <button type="button" disabled={saving} onClick={() => dialog.current.close()}>Cancel</button>
            <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Add Patient'}</button>
          </div>
        </form>
      </dialog>
      <div className="add-patient-status" role="status" aria-atomic="true">
        {toast && <p key={toast.message}>{toast.message}</p>}
      </div>
    </>
  );
}
