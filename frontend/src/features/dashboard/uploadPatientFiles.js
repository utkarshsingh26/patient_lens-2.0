import { patientApi } from '../../auth';

export async function uploadPatientFiles(path, field, files) {
  const body = new FormData();
  for (const file of files) body.append(field, file);

  try {
    const response = await patientApi(path, { method: 'POST', body });
    if (response.ok) return { failedCount: 0 };
    const failure = await response.json().catch(() => null);
    const detail = failure?.detail;
    return {
      failedCount: files.length - (detail?.uploaded?.length ?? 0),
      message: typeof detail === 'string' ? detail : detail?.message,
    };
  } catch {
    return { failedCount: files.length, message: 'Could not reach the patient service.' };
  }
}
