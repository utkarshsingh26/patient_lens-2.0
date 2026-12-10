import React, { useEffect, useRef, useState } from 'react';
import { patientApi } from '../../auth';

async function readReportApi(path, signal) {
  const response = await patientApi(path, { signal });
  if (response.ok) return response.json();
  const body = await response.json().catch(() => null);
  throw new Error(typeof body?.detail === 'string' ? body.detail : 'Could not load the report.');
}

export default function PatientReports({ patientId }) {
  const [reports, setReports] = useState(null);
  const [listError, setListError] = useState('');
  const [reportName, setReportName] = useState('');
  const [pages, setPages] = useState(null);
  const [readerError, setReaderError] = useState('');
  const dialog = useRef(null);
  const request = useRef(null);
  const reportPath = `/api/patients/${patientId}/reports`;

  useEffect(() => {
    const controller = new AbortController();
    readReportApi(reportPath, controller.signal)
      .then((items) => { if (!controller.signal.aborted) setReports(items); })
      .catch((error) => { if (!controller.signal.aborted) setListError(error.message); });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [reportPath]);

  async function openReport(report) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setReportName(report.file_name);
    setPages(null);
    setReaderError('');
    dialog.current.showModal();

    try {
      const result = await readReportApi(`${reportPath}/${report.report_id}/text`, controller.signal);
      if (!controller.signal.aborted) setPages(result.pages);
    } catch (error) {
      if (!controller.signal.aborted) setReaderError(error.message);
    }
  }

  return (
    <section className="workspace-panel workspace-reports" aria-labelledby="patient-reports">
      <h2 id="patient-reports">Reports</h2>
      {listError && <p role="alert">{listError}</p>}
      {!listError && !reports && <p role="status">Loading reports…</p>}
      {reports?.length === 0 && <p className="workspace-reports-empty">No reports yet.</p>}
      {reports?.length > 0 && (
        <ul className="workspace-report-list">
          {reports.map((report) => (
            <li key={report.report_id}>
              <button type="button" aria-haspopup="dialog" onClick={() => openReport(report)}>
                <strong>{report.file_name}</strong>
                <span>{report.file_type?.toUpperCase() || 'Report'} · <time dateTime={report.uploaded_on}>{report.uploaded_on.slice(0, 10)}</time></span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <dialog ref={dialog} className="workspace-report-dialog" aria-labelledby="workspace-report-title"
        onClose={() => { if (!dialog.current.open) request.current?.abort(); }}>
        <header>
          <h2 id="workspace-report-title">{reportName}</h2>
          <button type="button" onClick={() => dialog.current.close()}>Close</button>
        </header>
        <div className="workspace-report-text" tabIndex={0} aria-label="Report text">
          {readerError && <p role="alert">{readerError}</p>}
          {!readerError && !pages && <p role="status">Loading report text…</p>}
          {pages?.map((page) => (
            <div key={page.number ?? 'document'} className="workspace-report-page">
              {page.number != null && <h3>Page {page.number}</h3>}
              <p>{page.text}</p>
            </div>
          ))}
        </div>
      </dialog>
    </section>
  );
}
