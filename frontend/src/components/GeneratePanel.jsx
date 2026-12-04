import { useState } from "react";
import { addLinkSource, exportFlashcards, exportStudyPack, generate, getDueFlashcards, reviewFlashcard, uploadPdf } from "../api";

const GRADE_BUTTONS = [
  { label: "Again", grade: 1 },
  { label: "Hard", grade: 3 },
  { label: "Good", grade: 4 },
  { label: "Easy", grade: 5 },
];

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

export default function GeneratePanel({ workspaceId }) {
  const [out, setOut] = useState("");
  const [msg, setMsg] = useState("");
  const [due, setDue] = useState(null);
  const [flipped, setFlipped] = useState(false);
  const [linkUrl, setLinkUrl] = useState("");
  const [mindMap, setMindMap] = useState(null);

  async function onUpload(e) {
    const file = e.target.files[0];
    if (!file) return;
    const r = await uploadPdf(workspaceId, file);
    setMsg(r.filename ? `Ingested ${r.filename}: ${r.pages} pages, ${r.chunk_count} chunks${r.warning ? ` — ${r.warning}` : ""}` : (r.detail || "Upload failed"));
  }

  async function onAddLink() {
    const url = linkUrl.trim();
    if (!url) return;
    setMsg("Adding link…");
    const r = await addLinkSource(workspaceId, url);
    if (r.filename) {
      setMsg(`Ingested ${r.filename}: ${r.chunk_count} chunks`);
      setLinkUrl("");
    } else {
      setMsg(r.detail || "Could not add that link");
    }
  }

  async function run(kind) {
    const r = await generate(kind, workspaceId);
    setOut(JSON.stringify(r, null, 2));
  }

  async function runMindMap() {
    const r = await generate("mind-map", workspaceId);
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
  }

  return (
    <section className="panel">
      <h2>Material</h2>
      <input type="file" accept="application/pdf,image/jpeg,image/png,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/vnd.openxmlformats-officedocument.presentationml.presentation,text/plain,text/markdown,.docx,.pptx,.txt,.md" onChange={onUpload} />
      <div className="row">
        <input
          type="url"
          placeholder="Paste a web page or YouTube link"
          value={linkUrl}
          onChange={(e) => setLinkUrl(e.target.value)}
        />
        <button onClick={onAddLink}>Add from link</button>
      </div>
      {msg && <p className="mode">{msg}</p>}
      <div className="row">
        <button onClick={() => run("summary")}>Summary</button>
        <button onClick={() => run("flashcards")}>Flashcards</button>
        <button onClick={() => run("quiz")}>Quiz</button>
        <button onClick={runMindMap}>Mind map</button>
        <button onClick={startReview}>Review due</button>
      </div>
      <div className="row">
        <button onClick={() => onExport("flashcards")}>Export for Anki</button>
        <button onClick={() => onExport("study-pack")}>Export study pack (.md)</button>
      </div>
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
                    <button key={b.label} onClick={() => grade(b.grade)}>{b.label}</button>
                  ))}
                </div>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
