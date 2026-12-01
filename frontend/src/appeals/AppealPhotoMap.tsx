import { useEffect, useRef, useState } from 'react';
import { createPhotoMarkerLayout } from '../photoMapMarker';
import { escapeMapLabel, loadYandexMaps, type YMap } from '../yandexMaps';
import '../photo-map.css';

type Photo = {id: string; preview_url: string; original_url: string; stamp_latitude?: number | null; stamp_longitude?: number | null};

export default function AppealPhotoMap({photos, apiKey, number}: {photos: Photo[]; apiKey: string; number: string}) {
  const canvas = useRef<HTMLDivElement>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let closed = false;
    let map: YMap | undefined;
    loadYandexMaps(apiKey).then(sdk => {
      if (closed || !canvas.current) return;
      const features = photos.flatMap((p, i) => p.stamp_latitude == null || p.stamp_longitude == null ? [] : [{
        type: 'Feature' as const, id: i, geometry: {type: 'Point' as const, coordinates: [p.stamp_longitude, p.stamp_latitude] as [number, number]},
        properties: {photoPreviewUrl: p.preview_url, photoLabel: 'Фото ' + (i + 1), clusterCaption: 'Фото ' + (i + 1),
          balloonContentBody: `<a href="${escapeMapLabel(p.original_url)}" target="_blank" rel="noreferrer"><img class="map-photo-preview" src="${escapeMapLabel(p.preview_url)}" alt="Фото ${i+1}"/></a>`},
      }]);
      if (!features.length) return;
      setError('');
      map = new sdk.Map(canvas.current, {center: features[0].geometry.coordinates, zoom: 17, controls: ['zoomControl','fullscreenControl']});
      const layout = createPhotoMarkerLayout(sdk);
      const points = new sdk.ObjectManager({clusterize: true, geoObjectIconLayout: layout, clusterIconLayout: layout,
        geoObjectIconShape: {type: 'Rectangle', coordinates: [[-28,-64],[28,0]]},
        clusterIconShape: {type: 'Rectangle', coordinates: [[-28,-73],[37,0]]}});
      points.add({type: 'FeatureCollection', features});
      map.geoObjects.add(points);
      const bounds = points.getBounds();
      if (bounds && features.length > 1) map.setBounds(bounds, {checkZoomRange: true, zoomMargin: 40});
    }).catch(reason => {if (!closed) setError(reason.message);});
    return () => {closed = true; map?.destroy();};
  }, [apiKey, photos]);
  return <section><h1>Карта фотографий · {number}</h1>{error && <p role="alert">{error}</p>}
    <div ref={canvas} className="photo-map-canvas" style={{height:'55vh'}} aria-label="Места съёмки"/>
    <div className="appeal-evidence">{photos.map((p,i) => p.stamp_latitude != null && p.stamp_longitude != null &&
      <a key={p.id} href={p.original_url} target="_blank" rel="noreferrer">
        <img src={p.preview_url} loading="lazy" alt={'Фото ' + (i+1)}/>{p.stamp_latitude}, {p.stamp_longitude}</a>)}</div></section>;
}
