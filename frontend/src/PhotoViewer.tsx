import { useLayoutEffect, useRef } from 'react';
import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import './photo-viewer.css';

export default function PhotoViewer({photos, index, change, close}: {
  photos: {url: string; label: string}[]; index: number; change: (index: number) => void; close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => {if (element?.open) element.close();};
  }, []);

  const previous = index > 0;
  const next = index < photos.length - 1;
  return <dialog ref={dialog} className="chat-photo-viewer" aria-label="Просмотр фотографий"
    onCancel={event => {event.preventDefault(); close();}}
    onClick={event => {if (event.target === event.currentTarget) close();}}
    onKeyDown={event => {
      if (event.key === 'ArrowLeft' && previous) {event.preventDefault(); change(index - 1);}
      if (event.key === 'ArrowRight' && next) {event.preventDefault(); change(index + 1);}
    }}>
    <div className="chat-photo-viewer-toolbar">
      <span aria-live="polite">{index + 1} / {photos.length}</span>
      <button type="button" autoFocus aria-label="Закрыть просмотр" onClick={close}><X size={22}/></button>
    </div>
    <div className="chat-photo-viewer-stage">
      <button type="button" aria-label="Предыдущая фотография" aria-disabled={!previous} onClick={() => {if (previous) change(index - 1);}}><ChevronLeft size={28}/></button>
      <img key={photos[index].url} src={photos[index].url} alt={photos[index].label}/>
      <button type="button" aria-label="Следующая фотография" aria-disabled={!next} onClick={() => {if (next) change(index + 1);}}><ChevronRight size={28}/></button>
    </div>
  </dialog>;
}
