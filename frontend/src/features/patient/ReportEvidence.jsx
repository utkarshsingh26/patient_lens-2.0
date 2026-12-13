import React, { useEffect, useRef, useState } from 'react';
import { patientApi } from '../../auth';

function UnindexedReport({ patientId, reportId }) {
  const [result, setResult] = useState(null);
  useEffect(() => {
    const controller = new AbortController();
    patientApi(`/api/patients/${patientId}/reports/${reportId}/text`, { signal: controller.signal })
      .then(async (response) => {
        const data = await response.json();
        if (!controller.signal.aborted) setResult(response.ok ? data : { error: data.detail });
      })
      .catch(() => { if (!controller.signal.aborted) setResult({ error: 'Could not load this report.' }); });
    return () => controller.abort();
  }, [patientId, reportId]);
  if (!result) return <p role="status">Loading report text…</p>;
  if (!result.pages) return <p>{result.error || 'Report text unavailable.'}</p>;
  return result.pages.map(({ number, text }) => <p key={number ?? 'text'} className="workspace-evidence-chunk">{text}</p>);
}

const EVIDENCE_STATUS = {
  waiting: 'Waiting for the answer…',
  checking: 'Finding supporting passages…',
  ready: 'Highlighted passages support the latest answer.',
  empty: 'No supporting passages were identified for the latest answer.',
  unavailable: 'Could not identify supporting passages.',
};

export default function ReportEvidence({ patientId, evidenceStatus, highlightedIds }) {
  const [reports, setReports] = useState([]);
  const [offset, setOffset] = useState(0);
  const [nextOffset, setNextOffset] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const scrollWindow = useRef(null);
  const sentinel = useRef(null);
  const highlighted = new Set(highlightedIds);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    patientApi(`/api/patients/${patientId}/report-evidence?offset=${offset}`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error();
        const page = await response.json();
        if (!controller.signal.aborted) {
          setReports((current) => offset === 0 ? page.reports : [...current, ...page.reports]);
          setNextOffset(page.next_offset);
        }
      })
      .catch(() => { if (!controller.signal.aborted) setError(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [patientId, offset, attempt]);

  useEffect(() => {
    if (loading || error || nextOffset === null || nextOffset === offset || !sentinel.current) return;
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) setOffset(nextOffset);
    }, { root: scrollWindow.current, rootMargin: '0px 0px 120px 0px' });
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [loading, error, nextOffset, offset]);

  return (
    <section className="workspace-panel workspace-checker-panel" aria-labelledby="hallucination-checker">
      <h2 id="hallucination-checker">Hallucination checker</h2>
      {evidenceStatus && <p className="workspace-evidence-status" role="status">{EVIDENCE_STATUS[evidenceStatus]}</p>}
      <div ref={scrollWindow} className="workspace-evidence-window" tabIndex={0} aria-label="Reports and supporting passages">
        {reports.map((report) => (
          <article key={report.report_id} className="workspace-evidence-report">
            <h3>{report.file_name}</h3>
            {report.chunks.length ? report.chunks.map((chunk) => (
              <div className="workspace-evidence-chunk" key={chunk.chunk_id}>
                {chunk.page != null && <small>Page {chunk.page}</small>}
                {highlighted.has(chunk.chunk_id) ? <mark>{chunk.text}</mark> : <span>{chunk.text}</span>}
              </div>
            )) : <UnindexedReport patientId={patientId} reportId={report.report_id} />}
          </article>
        ))}
        {loading && <p role="status">Loading reports…</p>}
        {error && <p role="status">Could not load reports. <button type="button" onClick={() => setAttempt(attempt + 1)}>Retry</button></p>}
        {!loading && !error && reports.length === 0 && <p>No reports yet.</p>}
        {!loading && !error && nextOffset !== null && (
          <div ref={sentinel}><button type="button" onClick={() => setOffset(nextOffset)}>Load more reports</button></div>
        )}
      </div>
    </section>
  );
}
