import { useCallback, useEffect, useRef, useState } from "react";
import { addLinkSource, deleteDocument, exportAudioOverview, exportFlashcards, exportStudyPack, generate, getDocuments, getDueFlashcards, readableErrorMessage, retryDocumentEmbeddings, reviewFlashcard, uploadPdf } from "../api";
import {
  POLL_INTERVAL_MS, POLL_MAX_MS, canRetryEmbeddings, docStatus,
  docStatusLine, failedMessage,
  findStatusTransitions, hasProcessingDocuments, mergeDocument,
  processingMessage, readyMessage, reconcileDocuments,
} from "../documents";
import SubjectChips from "./SubjectChips";
import GenerationView from "./GenerationViews";
import { nextGenerationKey, normalizeGeneration } from "../generation";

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
  const [gen, setGen] = useState(null);
  // Monotonic per generation result; used as GenerationView's
  // key so each new quiz/flashcard set mounts with fresh
  // answer/position state instead of inheriting the last one.
  const [genKey, setGenKey] = useState(0);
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
  // Document whose retry-embeddings POST is in flight: its
  // button disables so a double click cannot double-claim.
  const [retryingDocId, setRetryingDocId] = useState(null);
  // Bumped when a new document starts processing, so polling
  // (re)starts with a fresh time budget even if an earlier
  // document already exhausted one.
  const [pollNonce, setPollNonce] = useState(0);

  // Latest-value refs for async completions: which workspace is
  // on screen now, the list currently shown (for transition
  // detection), and ids of just-ingested documents a stale GET
  // must not drop from the list.
  const workspaceRef = useRef(workspaceId);
  workspaceRef.current = workspaceId;
  const docsRef = useRef(null);
  const preserveIdsRef = useRef(new Set());
  // Sequence guard for document-list requests (loadDocs and
  // polling share it): only the latest issued request may apply
  // its result, so a slow earlier GET can never overwrite a
  // newer list — the race behind the stale material list.
  const docsSeqRef = useRef(0);
  // The parent does not memoize onDataChanged; reading it through
  // a ref keeps loadDocs stable across parent re-renders, so the
  // workspace-load effect below does not refire (and blank the
  // list) on every render.
  const onDataChangedRef = useRef(onDataChanged);
  onDataChangedRef.current = onDataChanged;

  function showDocs(next) {
    docsRef.current = next;
    setDocs(next);
  }

  // Subject switch: no generation/review/mind-map/audio state
  // from the previous subject may render under the new one.
  useEffect(() => {
    setGen(null); setDue(null); setMindMap(null); setAudio(null);
    setMsg(""); setLinkUrl(""); setFlipped(false);
  }, [workspaceId]);

  // Never leave the browser voice narrating a workspace the user
  // has navigated away from (or a panel that has unmounted).
  useEffect(() => {
    return () => window.speechSynthesis?.cancel();
  }, [workspaceId]);

  // Apply a server list for `forWorkspace`, ignoring responses
  // that arrive after the user switched workspace. With
  // announce, processing -> ready/failed transitions update the
  // msg line (and refresh dependent data when one becomes ready).
  const applyServerDocs = useCallback((forWorkspace, serverDocs, { announce = false, seq } = {}) => {
    if (workspaceRef.current !== forWorkspace) return;
    if (seq !== undefined && seq !== docsSeqRef.current) return;
    const prev = docsRef.current;
    const next = reconcileDocuments(serverDocs, prev, preserveIdsRef.current);
    // Once the server list itself shows a preserved document,
    // it no longer needs preserving.
    for (const d of Array.isArray(serverDocs) ? serverDocs : []) {
      if (d?.id != null) preserveIdsRef.current.delete(String(d.id));
    }
    showDocs(next);
    setDocsError("");
    if (!announce) return;
    const transitions = findStatusTransitions(prev, next);
    if (!transitions.length) return;
    setMsg(transitions
      .map((t) => (t.to === "ready" ? readyMessage(t.doc) : failedMessage(t.doc)))
      .join(" "));
    if (transitions.some((t) => t.to === "ready")) onDataChangedRef.current?.();
  }, []);

  const loadDocs = useCallback(() => {
    if (!workspaceId) return;
    const forWorkspace = workspaceId;
    const seq = ++docsSeqRef.current;
    getDocuments(forWorkspace)
      .then((d) => applyServerDocs(
        forWorkspace, Array.isArray(d) ? d : [], { announce: true, seq }))
      .catch((e) => {
        if (workspaceRef.current !== forWorkspace || seq !== docsSeqRef.current) return;
        // Keep any list already on screen; only the first load
        // settles to an empty list plus the error.
        if (docsRef.current === null) showDocs([]);
        setDocsError(readableErrorMessage(e, "Could not load your documents"));
      });
  }, [workspaceId, applyServerDocs]);

  useEffect(() => {
    preserveIdsRef.current = new Set();
    showDocs(null);
    setDocsError("");
    loadDocs();
  }, [loadDocs]);

  // While anything is processing in the background, poll the
  // list until it settles. Capped so a stuck document does not
  // poll forever; the interval is cleaned up on unmount,
  // workspace change, and once nothing is processing.
  const anyProcessing = hasProcessingDocuments(docs);
  useEffect(() => {
    if (!workspaceId || !anyProcessing) return undefined;
    const forWorkspace = workspaceId;
    const startedAt = Date.now();
    let inFlight = false;
    const timer = setInterval(() => {
      if (Date.now() - startedAt > POLL_MAX_MS) {
        clearInterval(timer);
        if (workspaceRef.current === forWorkspace) {
          setMsg("Still processing — this is taking longer than usual. "
            + "Your material will become searchable when it is ready; "
            + "reload the page to check again.");
        }
        return;
      }
      if (inFlight) return;
      inFlight = true;
      const seq = ++docsSeqRef.current;
      getDocuments(forWorkspace)
        .then((d) => applyServerDocs(
          forWorkspace, Array.isArray(d) ? d : [], { announce: true, seq }))
        .catch(() => {
          // A failed poll changes nothing on screen; the next
          // tick retries until the cap.
        })
        .finally(() => { inFlight = false; });
    }, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [workspaceId, anyProcessing, pollNonce, applyServerDocs]);

  // A confirmed ingest (file or link): show the returned document
  // in the list immediately, then reconcile with the server. The
  // optimistic merge is what keeps the list correct in-session
  // even if the follow-up GET is slow, fails, or is stale. A
  // processing document is not searchable yet, so dependent data
  // refreshes when polling sees it become ready, not now.
  function handleIngested(forWorkspace, r, readyMsg) {
    if (workspaceRef.current !== forWorkspace) return;
    showDocs(mergeDocument(docsRef.current, r));
    if (r.id != null) preserveIdsRef.current.add(String(r.id));
    const status = docStatus(r);
    if (status === "processing") {
      setMsg(processingMessage(r));
      setPollNonce((n) => n + 1);
    } else if (status === "failed") {
      setMsg(failedMessage(r));
    } else {
      setMsg(readyMsg);
      onDataChanged?.();
    }
    loadDocs();
  }

  async function uploadFile(file) {
    if (!file || uploading || addingLink) return;
    const forWorkspace = workspaceId;
    // Visible immediately, before the request starts: a large file
    // on a slow connection must never look like nothing happened.
    // The controls re-enable as soon as the upload request itself
    // returns, even while the document processes in the background.
    setUploading(true);
    setMsg("Uploading…");
    try {
      const r = await uploadPdf(forWorkspace, file);
      if (r?.filename) {
        handleIngested(forWorkspace, r,
          `Ingested ${r.filename}: ${r.pages} pages, ${r.chunk_count} chunks${r.warning ? ` — ${r.warning}` : ""}`);
      } else if (workspaceRef.current === forWorkspace) {
        setMsg("Upload failed — the server did not confirm the file. Please try again.");
      }
    } catch (e) {
      if (workspaceRef.current === forWorkspace) {
        setMsg(readableErrorMessage(e, "Upload failed"));
      }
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
    const forWorkspace = workspaceId;
    setAddingLink(true);
    setMsg("Adding link…");
    try {
      const r = await addLinkSource(forWorkspace, url);
      if (r?.filename) {
        if (workspaceRef.current === forWorkspace) setLinkUrl("");
        handleIngested(forWorkspace, r,
          `Ingested ${r.filename}: ${r.chunk_count} chunks${r.warning ? ` — ${r.warning}` : ""}`);
      } else if (workspaceRef.current === forWorkspace) {
        setMsg("Could not add that link — the server did not confirm it. Please try again.");
      }
    } catch (e) {
      if (workspaceRef.current === forWorkspace) {
        setMsg(readableErrorMessage(e, "Could not add that link"));
      }
    } finally {
      setAddingLink(false);
    }
  }

  async function onDeleteDoc(doc) {
    if (!window.confirm(
      `Delete "${doc.filename}"? Its chunks and anything generated from it will be removed.`)) {
      return;
    }
    const forWorkspace = workspaceId;
    try {
      await deleteDocument(doc.id);
      if (workspaceRef.current !== forWorkspace) return;
      // Remove it from the list at once (and stop preserving it
      // against stale GETs), then reconcile with the server.
      if (doc.id != null) preserveIdsRef.current.delete(String(doc.id));
      showDocs((docsRef.current || []).filter(
        (d) => String(d.id) !== String(doc.id)));
      setMsg(`Deleted ${doc.filename}`);
      loadDocs();
      onDataChanged?.();
    } catch (e) {
      if (workspaceRef.current !== forWorkspace) return;
      setMsg(readableErrorMessage(e, "Delete failed"));
      // The document is still on the server; make sure the list
      // shows it (e.g. a failed document awaiting re-upload).
      loadDocs();
    }
  }

  async function onRetryEmbeddings(doc) {
    if (retryingDocId != null) return;
    const forWorkspace = workspaceId;
    setRetryingDocId(doc.id);
    try {
      const r = await retryDocumentEmbeddings(doc.id);
      if (workspaceRef.current !== forWorkspace) return;
      handleIngested(forWorkspace, r,
        `Embeddings ready for ${r.filename}`);
    } catch (e) {
      if (workspaceRef.current === forWorkspace) {
        setMsg(readableErrorMessage(e, "Embedding retry failed"));
      }
    } finally {
      setRetryingDocId(null);
    }
  }

  async function run(kind, { force = false } = {}) {
    if (busyAction) return;
    if (docs !== null && docs.length === 0) {
      setGen(null);
      setMsg("Add material to this subject first — there is nothing to generate from yet.");
      return;
    }
    const forWorkspace = workspaceId;
    setBusyAction(kind);
    setMsg("Generating… this can take up to a minute on the free AI tier.");
    try {
      const r = await generate(kind, forWorkspace, count, { force });
      if (workspaceRef.current !== forWorkspace) return;
      const normalized = normalizeGeneration(kind, r);
      setGen(normalized);
      setGenKey((k) => nextGenerationKey(k));
      setMindMap(null); setAudio(null); setDue(null);
      setMsg(kind === "flashcards" && normalized.note ? normalized.note : "");
      if (kind === "flashcards") onDataChanged?.();
    } catch (e) {
      if (workspaceRef.current !== forWorkspace) return;
      // Clear stale output so an old result never looks like the
      // answer to the action that just failed.
      setGen(null);
      setMsg(readableErrorMessage(e, "Generation failed"));
    } finally {
      setBusyAction("");
    }
  }

  async function runMindMap() {
    if (busyAction) return;
    setBusyAction("mind-map");
    setMsg("Generating… this can take up to a minute on the free AI tier.");
    try {
      const r = await generate("mind-map", workspaceId, count);
      if (r?.mind_map) {
        setMindMap(r);
        setGen(null);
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
    setMsg("Generating… this can take up to a minute on the free AI tier.");
    try {
      const r = await generate("audio-overview", workspaceId, count);
      if (r?.script) {
        setAudio(r);
        setGen(null);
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
        <div className={`mat-item is-${docStatus(doc)}`} key={doc.id}>
          <div className="thumb" aria-hidden="true">{docBadge(doc)}</div>
          <div className="mat-meta">
            <b>{doc.filename}</b>
            <span className={`doc-status doc-status-${docStatus(doc)}`}>
              {docStatusLine(doc)}
            </span>
          </div>
          {canRetryEmbeddings(doc) && (
            <button
              type="button"
              className="doc-retry"
              aria-label={`Retry embeddings for ${doc.filename}`}
              disabled={retryingDocId != null}
              onClick={() => onRetryEmbeddings(doc)}
            >
              Retry embeddings
            </button>
          )}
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

      <GenerationView
        key={genKey}
        data={gen}
        onRetryQuiz={() => run("quiz", { force: true })}
      />
      {mindMap && (
        <div className="mindmap">
          {mindMap.mode === "extractive_scaffold" ? (
            <p className="mode">
              Built directly from the section headings and key
              sentences in your material.
            </p>
          ) : (
            <p className="mode">
              Mind map from your material
              {mindMap.sources?.length
                ? ` (pages ${mindMap.sources.join(", ")})`
                : ""}
              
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
              This narration script is cleaned-up text from your
              material.
            </p>
          ) : (
            <p className="mode">
              Narration script from your material
              {audio.sources?.length
                ? ` (pages ${audio.sources.join(", ")})`
                : ""}
              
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
