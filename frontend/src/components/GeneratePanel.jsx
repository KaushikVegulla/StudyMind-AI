import { useCallback, useEffect, useState } from "react";
import { addLinkSource, deleteDocument, exportAudioOverview, exportFlashcards, exportStudyPack, generate, getDocuments, getDueFlashcards, reviewFlashcard, uploadPdf } from "../api";
import SubjectChips from "./SubjectChips";

const GRADE_BUTTONS = [
  { label: "Again", grade: 1 },
  { label: "Hard", grade: 3 },
  { label: "Good", grade: 4 },
  { label: "Easy", grade: 5 },
];

const ACCEPT = "application/pdf,image/jpeg,image/png,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.presentationml.presentation,text/plain,text/markdown,.docx,.pptx,.txt,.md";

function docBadge(doc) {
  const name = (doc.filename || "").toLowerCase();
  if (name.includes("http")) return "WEB";
  const ext = name.split(".").pop();
  if (["pdf", "docx", "pptx", "txt", "md", "jpg", "png"].includes(ext)) {
    return ext.toUpperCase();
  }
  if (ext === "jpeg") return "JPG";
  return "FILE";
}

function MindMapNode({ node, depth }) {
  const kids = node.children || [];
  if (!kids.length) return <li className="mm-node">{node.title}</li>;
  return (
    <li className="mm-node">
      <details open={depth < 2}>
        <summary>{node.title}</summary>
        <ul>
          {kids.map((child, i) => (
            <MindMapNode key={i} node={child} depth={depth + 1} />
          ))}
        </ul>
      </details>
    </li>
  );
}

export default function GeneratePanel({
  workspaceId, workspaces, active, onSelect, onDataChanged,
  subjectsLoading,
}) {
  const [out, setOut] = useState("");
  const [msg, setMsg] = useState("");
  const [due, setDue] = useState(null);
  const [flipped, setFlipped] = useState(false);
  const [linkUrl, setLinkUrl] = useState("");
  const [mindMap, setMindMap] = useState(null);
  const [audio, setAudio] = useState(null);
  const [listening, setListening] = useState(false);
  const [paused, setPaused] = useState(false);
  const [docs, setDocs] = useState(null);
  const [docsError, setDocsError] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [count, setCount] = useState(5);

  // Never leave the browser voice narrating a workspace the user
  // has navigated away from (or a panel that has unmounted).
  useEffect(() => {
    return () => window.speechSynthesis?.cancel();
  }, [workspaceId]);

  const loadDocs = useCallback(() => {
    if (!workspaceId) return;
    getDocuments(workspaceId)
      .then((d) => { setDocs(Array.isArray(d) ? d : []); setDocsError(false); })
      .catch(() => { setDocs([]); setDocsError(true); });
  }, [workspaceId]);

  useEffect(() => { setDocs(null); loadDocs(); }, [loadDocs]);

  async function uploadFile(file) {
    if (!file) return;
    const r = await uploadPdf(workspaceId, file);
    setMsg(r.filename ? `Ingested ${r.filename}: ${r.pages} pages, ${r.chunk_count} chunks${r.warning ? ` — ${r.warning}` : ""}` : (r.detail || "Upload failed"));
    if (r.filename) { loadDocs(); onDataChanged?.(); }
  }

  function onUpload(e) {
    uploadFile(e.target.files[0]);
  }

  function onDrop(e) {
    e.preventDefault();
    setDragOver(false);
    uploadFile(e.dataTransfer.files?.[0]);
  }

  async function onAddLink() {
    const url = linkUrl.trim();
    if (!url) return;
    setMsg("Adding link…");
    const r = await addLinkSource(workspaceId, url);
    if (r.filename) {
      setMsg(`Ingested ${r.filename}: ${r.chunk_count} chunks`);
      setLinkUrl("");
      loadDocs();
      onDataChanged?.();
    } else {
      setMsg(r.detail || "Could not add that link");
    }
  }

  async function onDeleteDoc(doc) {
    if (!window.confirm(
      `Delete "${doc.filename}"? Its chunks and anything generated from it will be removed.`)) {
      return;
    }
    try {
      await deleteDocument(doc.id);
      loadDocs();
      onDataChanged?.();
    } catch (e) {
      setMsg(e.message);
    }
  }

  async function run(kind) {
    const r = await generate(kind, workspaceId, count);
    setOut(JSON.stringify(r, null, 2));
    if (kind === "flashcards" && !r.detail) onDataChanged?.();
  }

  async function runMindMap() {
    const r = await generate("mind-map", workspaceId, count);
    if (r.mind_map) {
      setMindMap(r);
      setOut("");
      setMsg("");
    } else {
      setMindMap(null);
      setMsg(r.detail || "Could not build a mind map");
    }
  }

  async function onExport(kind) {
    try {
      if (kind === "flashcards") await exportFlashcards(workspaceId);
      else await exportStudyPack(workspaceId);
      setMsg("");
    } catch (e) {
      setMsg(e.message);
    }
  }

  async function runAudioOverview() {
    stopListening();
    const r = await generate("audio-overview", workspaceId, count);
    if (r.script) {
      setAudio(r);
      setOut("");
      setMsg("");
    } else {
      setAudio(null);
      setMsg(r.detail || "Could not build an audio overview");
    }
  }

  // Browser-voice playback: the built-in speechSynthesis voice —
  // no quota, works offline, but it is the device voice, not the
  // AI voice (that one is the .wav download).
  function listen() {
    if (!audio?.script || !window.speechSynthesis) {
      setMsg("This browser has no built-in voice — use the AI-voice download instead");
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(audio.script);
    utterance.onend = () => { setListening(false); setPaused(false); };
    utterance.onerror = () => { setListening(false); setPaused(false); };
    window.speechSynthesis.speak(utterance);
    setListening(true);
    setPaused(false);
  }

  function togglePause() {
    if (!window.speechSynthesis) return;
    if (paused) {
      window.speechSynthesis.resume();
      setPaused(false);
    } else {
      window.speechSynthesis.pause();
      setPaused(true);
    }
  }

  function stopListening() {
    window.speechSynthesis?.cancel();
    setListening(false);
    setPaused(false);
  }

  async function onDownloadAudio() {
    try {
      await exportAudioOverview(workspaceId, count);
      setMsg("");
    } catch (e) {
      setMsg(e.message);
    }
  }

  async function startReview() {
    const r = await getDueFlashcards(workspaceId);
    setDue(r.flashcards || []);
    setFlipped(false);
  }

  async function grade(gradeValue) {
    const card = due[0];
    await reviewFlashcard(card.id, gradeValue);
    setDue(due.slice(1));
    setFlipped(false);
    onDataChanged?.();
  }

  const ACTIONS = [
    { label: "Summary", sub: "condense your material", onClick: () => run("summary") },
    { label: "Flashcards", sub: "spaced review deck", onClick: () => run("flashcards") },
    { label: "Quiz", sub: "test yourself", onClick: () => run("quiz") },
    { label: "Mind map", sub: "visual overview", onClick: runMindMap },
    { label: "Audio overview", sub: "listen & revise", onClick: runAudioOverview },
    { label: "Review due", sub: "what's due now", onClick: startReview },
  ];

  return (
    <div className="material">
      <SubjectChips workspaces={workspaces} active={active} onSelect={onSelect} loading={subjectsLoading} />

      <div
        className={`dropzone${dragOver ? " over" : ""}`}
        data-tutorial="add-notes"
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
      >
        <div className="big">Drop your PDF / notes here</div>
        <p>PDF, Word, PowerPoint, text, Markdown — or a photo of handwritten notes (read with OCR).</p>
        <label className="browse-btn">
          Browse files
          <input type="file" accept={ACCEPT} onChange={onUpload} hidden />
        </label>
      </div>

      <div className="linkrow">
        <input
          type="url"
          placeholder="Paste a web page or YouTube link"
          aria-label="Paste a web page or YouTube link"
          value={linkUrl}
          onChange={(e) => setLinkUrl(e.target.value)}
        />
        <button type="button" onClick={onAddLink}>Add</button>
      </div>

      {msg && <p className="mode">{msg}</p>}

      <h2 className="sec-label">Your material</h2>
      {docs === null && <p className="mode">Loading…</p>}
      {docsError && (
        <p className="mode">Could not load your documents — the backend could not be reached.</p>
      )}
      {docs && docs.length === 0 && !docsError && (
        <p className="cap-note">No material yet — add your first file or link above.</p>
      )}
      {docs && docs.map((doc) => (
        <div className="mat-item" key={doc.id}>
          <div className="thumb" aria-hidden="true">{docBadge(doc)}</div>
          <div className="mat-meta">
            <b>{doc.filename}</b>
            <span>
              {doc.pages} page{doc.pages === 1 ? "" : "s"} · {doc.chunk_count} chunk{doc.chunk_count === 1 ? "" : "s"}
              {doc.pages_needing_ocr
                ? ` · ${doc.pages_needing_ocr} page${doc.pages_needing_ocr === 1 ? "" : "s"} awaiting OCR`
                : ""}
            </span>
          </div>
          <button
            type="button"
            className="doc-delete"
            aria-label={`Delete ${doc.filename}`}
            onClick={() => onDeleteDoc(doc)}
          >
            Delete
          </button>
        </div>
      ))}

      <h2 className="sec-label">Generate</h2>
      <label className="count-row">
        How many?
        <select
          value={count}
          onChange={(e) => setCount(Number(e.target.value))}
          aria-label="Number of items to generate"
        >
          {[5, 10, 15, 20].map((n) => (
            <option key={n} value={n}>{n}</option>
          ))}
        </select>
      </label>
      {ACTIONS.map((a) => (
        <button key={a.label} type="button" className="action-row" onClick={a.onClick}>
          {a.label} <small>· {a.sub}</small>
          <span className="arr" aria-hidden="true">›</span>
        </button>
      ))}
      <p className="cap-note exports-line">
        Exports —{" "}
        <button type="button" className="text-link" onClick={() => onExport("flashcards")}>
          Export for Anki
        </button>{" "}
        ·{" "}
        <button type="button" className="text-link" onClick={() => onExport("study-pack")}>
          Export study pack (.md)
        </button>{" "}
        — as plain links, not primary buttons. Generated items are saved, so they survive leaving the chat.
      </p>

      {out && <pre className="output">{out}</pre>}
      {mindMap && (
        <div className="mindmap">
          {mindMap.mode === "extractive_scaffold" ? (
            <p className="mode">
              Extractive scaffold — built from the section headings and key
              sentences in your material, not by the AI model.
            </p>
          ) : (
            <p className="mode">
              Mind map from your material
              {mindMap.sources?.length
                ? ` (pages ${mindMap.sources.join(", ")})`
                : ""}
              {mindMap.cached ? " · cached" : ""}
            </p>
          )}
          <ul className="mindmap-tree">
            <MindMapNode node={mindMap.mind_map} depth={0} />
          </ul>
        </div>
      )}
      {audio && (
        <div className="audio-overview">
          {audio.mode === "extractive_scaffold" ? (
            <p className="mode">
              Extractive scaffold — this narration script is cleaned-up text
              from your material (the stored summary), not written by the AI
              model.
            </p>
          ) : (
            <p className="mode">
              Narration script from your material
              {audio.sources?.length
                ? ` (pages ${audio.sources.join(", ")})`
                : ""}
              {audio.cached ? " · cached" : ""}
            </p>
          )}
          <div className="row">
            {!listening ? (
              <button type="button" onClick={listen}>Listen (browser voice)</button>
            ) : (
              <>
                <button type="button" onClick={togglePause}>{paused ? "Resume" : "Pause"}</button>
                <button type="button" onClick={stopListening}>Stop</button>
              </>
            )}
            <button type="button" onClick={onDownloadAudio}>Download AI-voice audio (.wav)</button>
          </div>
          <details>
            <summary>Narration script</summary>
            <p>{audio.script}</p>
          </details>
        </div>
      )}
      {due && (
        <div className="review">
          {due.length === 0 ? (
            <p className="mode">No flashcards due. Generate some, or come back later.</p>
          ) : (
            <>
              <p className="mode">{due.length} card{due.length === 1 ? "" : "s"} due</p>
              <div className="flashcard" onClick={() => setFlipped(!flipped)}>
                <p>{flipped ? due[0].back : due[0].front}</p>
                <p className="mode">{flipped ? "Click to see the front" : "Click to flip"}</p>
              </div>
              {flipped && (
                <div className="row">
                  {GRADE_BUTTONS.map((b) => (
                    <button type="button" key={b.label} onClick={() => grade(b.grade)}>{b.label}</button>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
