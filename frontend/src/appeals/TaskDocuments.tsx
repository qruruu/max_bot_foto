import { ArrowUpRight, Download, File, Paperclip } from 'lucide-react';

export type TaskDocument = {id: string; name: string; url: string; size_bytes?: number; preview_url?: string};
const sizes = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 1});

function fileSize(bytes: number) {
  if (bytes < 1024) return sizes.format(bytes) + ' Б';
  return bytes < 1024 ** 2 ? sizes.format(bytes / 1024) + ' КБ' : sizes.format(bytes / 1024 ** 2) + ' МБ';
}

export default function TaskDocuments({files}: {files: TaskDocument[]}) {
  return <section className="panel appeal-attachments">
    <h3><Paperclip size={17} aria-hidden="true"/>Документы задачи
      <span className="appeal-document-count" aria-label={'Количество: ' + files.length}>{files.length}</span>
    </h3>
    <ul className="appeal-documents">
      {files.map(file => {
        const extension = file.name.match(/\.(pdf|docx?|xlsx?)$/i)?.[1].toUpperCase();
        const format = extension === 'PDF' ? 'pdf' : extension?.startsWith('DOC') ? 'word' : extension ? 'excel' : undefined;
        const metadata = [extension, file.size_bytes === undefined ? null : fileSize(file.size_bytes)].filter(Boolean).join(' · ');
        return <li key={file.id} className="appeal-document" data-format={format}>
          <span className="appeal-document-icon" aria-hidden="true">{extension ?? <File size={16}/>}</span>
          <span className="appeal-document-copy">
            <span className="appeal-document-name">{extension ? file.name.slice(0, -(extension.length + 1)) : file.name}</span>
            {metadata && <span className="appeal-document-extension">{metadata}</span>}
          </span>
          <span className="appeal-document-actions">
            {file.preview_url && <a href={file.preview_url} target="_blank" rel="noopener noreferrer" title="Открыть PDF"
              aria-label={'Открыть ' + file.name}><ArrowUpRight size={17} aria-hidden="true"/></a>}
            <a href={file.url} title="Скачать" aria-label={'Скачать ' + file.name}><Download size={17} aria-hidden="true"/></a>
          </span>
        </li>;
      })}
    </ul>
  </section>;
}
