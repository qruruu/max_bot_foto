import { useEffect, useMemo, useState } from 'react';
import { api } from '../api';
import PhotoMapPanel from '../PhotoMapPanel';
import PhotoViewer from '../PhotoViewer';

type Appeal = {
  number: string;
  work_type_name: string;
  yandex_maps_api_key: string;
  photos: {
    preview_url: string;
    original_url: string;
    captured_at: string;
    stamp_latitude: number | null;
    stamp_longitude: number | null;
  }[];
};

const allowedEndpoint = /^\/(?:appeals(?:\/shared-view)?|platform\/appeals|inspection\/(?:shared-appeals|organizations\/[0-9a-f-]{36}\/appeals))$/;

export default function AppealPhotoMap() {
  const params = new URLSearchParams(window.location.search);
  const endpoint = params.get('endpoint') || '';
  const id = params.get('appeal') || '';
  const valid = allowedEndpoint.test(endpoint) && /^[1-9]\d*$/.test(id) && Number(id) <= 2147483647;
  const [activePhoto, setActivePhoto] = useState<number>();
  const [detail, setDetail] = useState<Appeal>();
  const [error, setError] = useState('');
  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    api<Appeal>(endpoint + '/' + id, 'GET', undefined, controller.signal).then(result => {
      if (!controller.signal.aborted) {
        document.title = 'Карта фотографий · ' + result.number;
        setDetail(result);
      }
    }).catch(reason => {if (!controller.signal.aborted) setError(reason.message);});
    return () => controller.abort();
  }, [valid, endpoint, id]);

  const photos = useMemo(() => detail?.photos.flatMap((photo, index) =>
    photo.stamp_latitude == null || photo.stamp_longitude == null ? [] : [{
      id: index + 1, latitude: photo.stamp_latitude, longitude: photo.stamp_longitude,
      photo_date: null, photo_time: null, received_at: photo.captured_at,
      work_type_name: detail.work_type_name, preview_url: photo.preview_url, original_url: photo.original_url,
    }]), [detail]);

  if (!valid || error) return <p role="alert">{error || 'Некорректная ссылка на карту фотографий.'}</p>;
  if (!detail || !photos) return <p role="status">Открываем карту фотографий…</p>;
  if (!photos.length) return <p role="status">На фотографиях обращения пока нет распознанных координат.</p>;
  const index = photos.findIndex(photo => photo.id === activePhoto);
  return <main className="photo-map-entry">
    <PhotoMapPanel endpoint={endpoint} filterQuery="" revision={0} listAction={null}
      apiKey={detail.yandex_maps_api_key} timezone="Asia/Yekaterinburg" localPhotos={photos}
      openPhoto={setActivePhoto} photoHref={photoId => photos.find(photo => photo.id === photoId)!.original_url}/>
    {index >= 0 && <PhotoViewer
      photos={photos.map(photo => ({url: photo.original_url, label: 'Фото №' + photo.id}))}
      index={index} change={next => setActivePhoto(photos[next].id)} close={() => setActivePhoto(undefined)}/>}
  </main>;
}
