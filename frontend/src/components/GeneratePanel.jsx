import { useCallback, useEffect, useState } from "react";
import { addLinkSource, deleteDocument, exportAudioOverview, exportFlashcards, exportStudyPack, generate, getDocuments, getDueFlashcards, readableErrorMessage, reviewFlashcard, uploadPdf } from "../api";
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
  const [docsError, setDocsError] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const [count, setCount] = useState(5);
  // File upload and link ingestion share the msg line, so they
  // exclude each other: one ingest at a time, controls disabled.
  const [uploading, setUploading] = useState(false);
  const [addingLink, setAddingLink] = useState(false);
  // Label of the generate/review/export action in flight, so its
  // controls disable instead of firing parallel LLM calls.
  const [busyAction, setBusyAction] = useState("");

  // Never leave the browser voice narrating a workspace the user
  // has navigated away from (or a panel that has unmounted).
  useEffect(() => {
    return () => window.speechSynthesis?.cancel();
  }, [workspaceId]);

  const loadDocs = useCallback(() => {
    if (!workspaceId) return;
    getDocuments(workspaceId)
      .then((d) => { setDocs(Array.isArray(d) ? d : []); setDocsError(""); })
      .catch((e) => {
        // Keep any list already on screen; only the first load
        // settles to an empty list plus the error.
        setDocs((prev) => prev ?? []);
        setDocsError(readableErrorMessage(e, "Could not load your documents"));
      });
  }, [workspaceId]);

  useEffect(() => { setDocs(null); setDocsError(""); loadDocs(); }, [loadDocs]);

  async function uploadFile(file) {
    if (!file || uploading || addingLink) return;
    // Visible immediately, before the request starts: a large file
    // on a slow connection must never look like nothing happened.
    setUploading(true);
    setMsg("Uploading…");
    try {
      const r = await uploadPdf(workspaceId, file);
      if (r?.filename) {
        setMsg(`Ingested ${r.filename}: ${r.pages} pages, ${r.chunk_count} chunks${r.warning ? ` — ${r.warning}` : ""}`);
        loadDocs();
        onDataChanged?.();
      } else {
        setMsg("Upload failed — the server did not confirm the file. Please try again.");
      }
    } catch (e) {
      setMsg(readableErrorMessage(e, "Upload failed"));
    } finally {
      setUploading(false);
    }
  }

  function onUpload(e) {
    const file = e.target.files?.[0];
    // Clear the input so picking the same file again (e.g. after a
    // failed upload) still fires onChange.
    e.target.value = "";
    uploadFile(file);
  }

  function onDrop(e) {
    e.preventDefault();
    setDragOver(false);
    if (!uploading && !addingLink) uploadFile(e.dataTransfer.files?.[0]);
  }

  async function onAddLink() {
    const url = linkUrl.trim();
    if (!url || addingLink || uploading) return;
    setAddingLink(true);
    setMsg("Adding link…");
    try {
      const r = await addLinkSource(workspaceId, url);
      if (r?.filename) {
        setMsg(`Ingested ${r.filename}: ${r.chunk_count} chunks`);
        setLinkUrl("");
        loadDocs();
        onDataChanged?.();
      } else {
        setMsg("Could not add that link — the server did not confirm it. Please try again.");
      }
    } catch (e) {
      setMsg(readableErrorMessage(e, "Could not add that link"));
    } finally {
      setAddingLink(false);
    }
  }

  async function onDeleteDoc(doc) {
    if (!window.confirm(
      `Delete "${doc.filename}"? Its chunks and anything generated from it will be removed.`)) {
      return;
    }
    try {
      await deleteDocument(doc.id);
      setMsg(`Deleted ${doc.filename}`);
      loadDocs();
      onDataChanged?.();
    } catch (e) {
      setMsg(readableErrorMessage(e, "Delete failed"));
    }
  }

  async function run(kind) {
    if (busyAction) return;
    setBusyAction(kind);
    setMsg("Generating…");
    try {
      const r = await generate(kind, workspaceId, count);
      setOut(JSON.stringify(r, null, 2));
      setMsg("");
      if (kind === "flashcards") onDataChanged?.();
    } catch (e) {
      // Clear stale output so an old result never looks like the
      // answer to the action that just failed.
      setOut("");
      setMsg(readableErrorMessage(e, "Generation failed"));
    } finally {
      setBusyAction("");
    }
  }

  async function runMindMap() {
    if (busyAction) return;
    setBusyAction("mind-map");
    setMsg("Generating…");
    try {
      const r = await generate("mind-map", workspaceId, count);
      if (r?.mind_map) {
        setMindMap(r);
        setOut("");
        setMsg("");
      } else {
        setMindMap(null);
        setMsg("Could not build a mind map — the server returned no map. Please try again.");
      }
    } catch (e) {
      setMindMap(null);
      setMsg(readableErrorMessage(e, "Could not build a mind map"));
    } finally {
      setBusyAction("");
    }
  }

  async function onExport(kind) {
    if (busyAction) return;
    setBusyAction(`export-${kind}`);
    try {
      if (kind === "flashcards") await exportFlashcards(workspaceId);
      else await exportStudyPack(workspaceId);
      setMsg("");
    } catch (e) {
      setMsg(readableErrorMessage(e, "Export failed"));
    } finally {
      setBusyAction("");
    }
  }

  async function runAudioOverview() {
    if (busyAction) return;
    stopListening();
    setBusyAction("audio-overview");
    setMsg("Generating…");
    try {
      const r = await generate("audio-overview", workspaceId, count);
      if (r?.script) {
        setAudio(r);
        setOut("");
        setMsg("");
      } else {
        setAudio(null);
        setMsg("Could not build an audio overview — the server returned no script. Please try again.");
      }
    } catch (e) {
      setAudio(null);
      setMsg(readableErrorMessage(e, "Could not build an audio overview"));
    } finally {
      setBusyAction("");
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
    if (busyAction) return;
    setBusyAction("export-audio");
    setMsg("Preparing audio download…");
    try {
      await exportAudioOverview(workspaceId, count);
      setMsg("");
    } catch (e) {
      setMsg(readableErrorMessage(e, "Export failed"));
    } finally {
      setBusyAction("");
    }
  }

  async function startReview() {
    if (busyAction) return;
    setBusyAction("review");
    try {
      const r = await getDueFlashcards(workspaceId);
      setDue(Array.isArray(r?.flashcards) ? r.flashcards : []);
      setFlipped(false);
      setMsg("");
    } catch (e) {
      setDue(null);
      setMsg(readableErrorMessage(e, "Could not load due flashcards"));
    } finally {
      setBusyAction("");
    }
  }

  async function grade(gradeValue) {
    const card = due?.[0];
    if (!card || busyAction) return;
    setBusyAction("grade");
    try {
      await reviewFlashcard(card.id, gradeValue);
      setDue(due.slice(1));
      setFlipped(false);
      setMsg("");
      onDataChanged?.();
    } catch (e) {
      // Keep the card on screen: the grade was not saved.
      setMsg(readableErrorMessage(e, "Could not save that review"));
    } finally {
      setBusyAction("");
    }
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
        className={`dropzone${dragOver && !uploading ? " over" : ""}`}
        data-tutorial="add-notes"
        aria-busy={uploading}
        onDragOver={(e) => { e.preventDefault(); if (!uploading && !addingLink) setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
      >
        <div className="big">{uploading ? "Uploading…" : "Drop your PDF / notes here"}</div>
        <p>PDF, Word, PowerPoint, text, Markdown — or a photo of handwritten notes (read with OCR).</p>
        <label className="browse-btn" aria-disabled={uploading || addingLink}>
          {uploading ? "Uploading…" : "Browse files"}
          <input type="file" accept={ACCEPT} onChange={onUpload} disabled={uploading || addingLink} hidden />
        </label>
      </div>

      <div className="linkrow">
        <input
          type="url"
          placeholder="Paste a web page or YouTube link"
          aria-label="Paste a web page or YouTube link"
          value={linkUrl}
          disabled={addingLink || uploading}
          onChange={(e) => setLinkUrl(e.target.value)}
        />
        <button type="button" onClick={onAddLink} disabled={addingLink || uploading || !linkUrl.trim()}>
          {addingLink ? "Adding…" : "Add"}
        </button>
      </div>

      {msg && <p className="mode" role="status">{msg}</p>}

      <h2 className="sec-label">Your material</h2>
      {docs === null && <p className="mode">Loading…</p>}
      {docsError && (
        <p className="mode">
          {docsError}{" "}
          <button type="button" className="text-link" onClick={loadDocs}>Retry</button>
        </p>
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
          disabled={Boolean(busyAction)}
          onChange={(e) => setCount(Number(e.target.value))}
          aria-label="Number of items to generate"
        >
          {[5, 10, 15, 20].map((n) => (
            <option key={n} value={n}>{n}</option>
          ))}
        </select>
      </label>
      {ACTIONS.map((a) => (
        <button
          key={a.label}
          type="button"
          className="action-row"
          disabled={Boolean(busyAction)}
          onClick={a.onClick}
        >
          {a.label} <small>· {a.sub}</small>
          <span className="arr" aria-hidden="true">›</span>
        </button>
      ))}
      <p className="cap-note exports-line">
        Exports —{" "}
        <button type="button" className="text-link" disabled={Boolean(busyAction)} onClick={() => onExport("flashcards")}>
          Export for Anki
        </button>{" "}
        ·{" "}
        <button type="button" className="text-link" disabled={Boolean(busyAction)} onClick={() => onExport("study-pack")}>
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
            <button type="button" disabled={Boolean(busyAction)} onClick={onDownloadAudio}>
              {busyAction === "export-audio" ? "Preparing…" : "Download AI-voice audio (.wav)"}
            </button>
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
                    <button
                      type="button"
                      key={b.label}
                      disabled={Boolean(busyAction)}
                      onClick={() => grade(b.grade)}
                    >
                      {b.label}
                    </button>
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
