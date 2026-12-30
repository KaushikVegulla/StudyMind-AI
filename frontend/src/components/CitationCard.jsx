export default function CitationCard({ citation }) {
  return (
    <div className="citation">
      <strong>{citation.document}</strong>
      {citation.page ? <> — page {citation.page}</> : null}
      {citation.text && <p>{citation.text}…</p>}
    </div>
  );
}
