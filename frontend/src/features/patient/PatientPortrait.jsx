import React, { useEffect, useState } from 'react';
import { patientApi } from '../../auth';

export default function PatientPortrait({ patient: { id, name, pictureRevision } }) {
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
    <div className="patient-portrait" aria-hidden="true">
      {imageUrl
        ? <img src={imageUrl} alt="" onError={() => setImageUrl('')} />
        : name.split(' ').slice(0, 2).map((part) => part[0]).join('')}
    </div>
  );
}
