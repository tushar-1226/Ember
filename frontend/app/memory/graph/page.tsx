"use client";

/**
 * The knowledge graph, one neighbourhood at a time. Pick someone or something
 * and it shows what they are connected to: relations (a solid line, labelled)
 * and what they are mentioned together with (a dashed line). Clicking a node
 * opens its neighbours too, so the graph grows from where the user starts
 * instead of drawing everything at once. Monochrome like the rest of the app:
 * the selected node in full ink, the rest muted, and nothing moves once the
 * layout settles. Data from backend/agent/entities.py.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { humanize } from "@/lib/errors";
import {
  getEntities,
  getEntityNeighbors,
  scanEntities,
  type EntityGraph,
  type EntityKind,
  type EntitySummary,
} from "@/lib/api";

const ForceGraph2D = dynamic(() => import("react-force-graph-2d"), { ssr: false });

type GNode = { id: string; name: string; kind: EntityKind; x?: number; y?: number };
type GLink = { source: string | GNode; target: string | GNode; label: string; kind: "relation" | "co" };

const KINDS: { key: "" | EntityKind; label: string }[] = [
  { key: "", label: "All" },
  { key: "person", label: "People" },
  { key: "place", label: "Places" },
  { key: "org", label: "Organisations" },
  { key: "project", label: "Projects" },
  { key: "thing", label: "Things" },
  { key: "topic", label: "Topics" },
];

function cssVar(name: string, fallback: string) {
  if (typeof window === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

const endId = (x: string | GNode) => (typeof x === "string" ? x : x.id);

/** "works at" -> "work at" after "You" (mirrors backend/agent/entities.py verb_for_you). */
function verbForYou(phrase: string) {
  const [w, ...rest] = phrase.split(" ");
  const irregular: Record<string, string> = { is: "are", has: "have", does: "do", was: "were" };
  const first = irregular[w] ?? (w.length > 3 && w.endsWith("s") && !w.endsWith("ss") ? w.slice(0, -1) : w);
  return [first, ...rest].join(" ");
}

export default function GraphPage() {
  const [list, setList] = useState<EntitySummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [kind, setKind] = useState<"" | EntityKind>("");
  const [selected, setSelected] = useState<string | null>(null);
  const [nodes, setNodes] = useState<Record<string, GNode>>({});
  const [links, setLinks] = useState<Record<string, GLink>>({});
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [scan, setScan] = useState<{ busy: boolean; note: string | null }>({ busy: false, note: null });
  const [width, setWidth] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  const [ink] = useState(() => ({
    fg: cssVar("--color-foreground", "#fafafa"),
    muted: cssVar("--color-muted", "#a1a1a1"),
    faint: cssVar("--color-faint", "#6b6b6b"),
    line: cssVar("--color-border", "#262626"),
  }));

  const loadList = useCallback(() => {
    getEntities(q.trim() || undefined, kind || undefined)
      .then(setList)
      .catch(() => setError("Couldn't load the graph."));
  }, [q, kind]);

  useEffect(() => {
    const t = setTimeout(loadList, 200);
    return () => clearTimeout(t);
  }, [loadList]);

  const expand = useCallback((id: string) => {
    if (id === "self") return;
    getEntityNeighbors(id)
      .then((g: EntityGraph) => {
        setNodes((prev) => {
          const next = { ...prev };
          for (const n of g.nodes) next[n.id] = next[n.id] ?? { ...n };
          return next;
        });
        setLinks((prev) => {
          const next = { ...prev };
          for (const e of g.edges) {
            const k = [e.source, e.target].sort().join("|") + "|" + e.label;
            next[k] = next[k] ?? { source: e.source, target: e.target, label: e.label, kind: e.kind };
          }
          return next;
        });
        setExpanded((prev) => new Set(prev).add(id));
      })
      .catch(() => setError("Couldn't load that part of the graph."));
  }, []);

  function start(id: string) {
    setNodes({});
    setLinks({});
    setExpanded(new Set());
    setSelected(id);
    expand(id);
  }

  // ?entity=<id> from an entity page; otherwise the most mentioned one.
  useEffect(() => {
    if (selected || !list) return;
    const fromUrl = new URLSearchParams(window.location.search).get("entity");
    const first = fromUrl || list[0]?.id;
    // Starting point chosen once the list (or URL) is known.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (first) start(first);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list]);

  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, [list]);

  const data = useMemo(() => ({ nodes: Object.values(nodes), links: Object.values(links) }), [nodes, links]);
  const sel = selected ? nodes[selected] : null;
  const selLinks = selected
    ? Object.values(links).filter((l) => endId(l.source) === selected || endId(l.target) === selected)
    : [];

  async function runScan() {
    setScan({ busy: true, note: null });
    try {
      const r = await scanEntities();
      setScan({
        busy: false,
        note: r.remaining
          ? `Read ${r.scanned} memories. ${r.remaining} left: run it again to continue.`
          : r.scanned
            ? `Read ${r.scanned} memories. All caught up.`
            : "All caught up.",
      });
      loadList();
      if (selected) start(selected);
    } catch (e) {
      setScan({ busy: false, note: humanize(e, "Couldn't read your memories just now.") });
    }
  }

  const chip = "rounded-full border px-3 py-1 text-[12px] transition-colors";

  if (error && !list) return <p className="text-[14px] text-muted">{error}</p>;
  if (!list) return <p className="font-mono text-[12px] text-faint">Loading</p>;

  return (
    <div>
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Find someone or something"
          aria-label="Search the graph"
          className="w-full rounded-xl border border-border-soft bg-surface px-4 py-2.5 text-[14px] text-foreground placeholder:text-faint focus:outline-none focus:ring-1 focus:ring-foreground/30 lg:max-w-xs"
        />
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Kind">
          {KINDS.map((k) => (
            <button
              key={k.key}
              type="button"
              aria-pressed={kind === k.key}
              onClick={() => setKind(k.key)}
              className={`${chip} ${
                kind === k.key ? "border-foreground bg-foreground text-void" : "border-border-soft text-muted hover:text-foreground"
              }`}
            >
              {k.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          disabled={scan.busy}
          onClick={runScan}
          className="font-mono text-[11px] text-faint underline-offset-4 hover:text-foreground hover:underline disabled:opacity-40 lg:ml-auto"
          title="Older memories were saved before Ember tracked who and what they mention"
        >
          {scan.busy ? "reading older memories" : "find connections in older memories"}
        </button>
      </div>
      {scan.note && <p className="mt-2 text-[13px] text-muted">{scan.note}</p>}

      {list.length === 0 ? (
        <div className="mt-6 rounded-2xl border border-border-soft bg-surface p-8 text-muted">
          {q || kind ? (
            "Nothing matches."
          ) : (
            <>
              No one and nothing yet.{" "}
              <Link href="/reflect" className="text-foreground underline-offset-4 hover:underline">
                Start a chat
              </Link>{" "}
              and tell Ember about the people and places in your life.
            </>
          )}
        </div>
      ) : (
        <>
          <ul className="mt-4 flex flex-wrap gap-1.5" aria-label="Start from">
            {list.slice(0, 30).map((e) => (
              <li key={e.id}>
                <button
                  type="button"
                  onClick={() => start(e.id)}
                  aria-pressed={selected === e.id}
                  className={`${chip} ${
                    selected === e.id ? "border-foreground text-foreground" : "border-border-soft text-muted hover:text-foreground"
                  }`}
                >
                  {e.name}
                  <span className="ml-1.5 font-mono text-[10px] text-faint">{e.fact_count}</span>
                </button>
              </li>
            ))}
          </ul>

          <div className="mt-4 grid gap-4 lg:grid-cols-[1fr_280px]">
            <div ref={boxRef} className="h-[560px] overflow-hidden rounded-2xl border border-border-soft bg-surface">
              {width > 0 && data.nodes.length > 0 && (
                <ForceGraph2D
                  graphData={data}
                  width={width}
                  height={560}
                  backgroundColor="rgba(0,0,0,0)"
                  nodeLabel={(n) => (n as GNode).name}
                  linkLabel={(l) => (l as GLink).label}
                  linkColor={() => ink.line}
                  linkLineDash={(l) => ((l as GLink).kind === "co" ? [2, 3] : null)}
                  linkDirectionalArrowLength={(l) => ((l as GLink).kind === "relation" ? 3 : 0)}
                  linkDirectionalArrowRelPos={1}
                  cooldownTicks={120}
                  onNodeClick={(n) => {
                    const node = n as GNode;
                    if (node.id === "self") return;
                    setSelected(node.id);
                    if (!expanded.has(node.id)) expand(node.id);
                  }}
                  nodeCanvasObject={(obj, ctx, scale) => {
                    const n = obj as GNode;
                    const isSel = n.id === selected;
                    const r = isSel ? 6 : n.id === "self" ? 5 : 4;
                    ctx.beginPath();
                    ctx.arc(n.x ?? 0, n.y ?? 0, r, 0, 2 * Math.PI);
                    ctx.fillStyle = isSel || n.id === "self" ? ink.fg : expanded.has(n.id) ? ink.muted : ink.faint;
                    ctx.fill();
                    const size = 11 / scale;
                    ctx.font = `${size}px ui-monospace, monospace`;
                    ctx.fillStyle = isSel ? ink.fg : ink.muted;
                    ctx.textAlign = "center";
                    ctx.fillText(n.name, n.x ?? 0, (n.y ?? 0) + r + size + 2 / scale);
                  }}
                />
              )}
            </div>

            <aside className="rounded-2xl border border-border-soft bg-surface p-5">
              {sel ? (
                <>
                  <p className="font-mono text-[11px] uppercase tracking-[0.2em] text-faint">{sel.kind}</p>
                  <h2 className="mt-1 text-[17px] text-foreground">{sel.name}</h2>
                  <Link
                    href={`/entity/${encodeURIComponent(sel.id)}`}
                    className="mt-1 inline-block text-[13px] text-foreground underline-offset-4 hover:underline"
                  >
                    Open page
                  </Link>
                  <ul className="mt-4 space-y-1.5 text-[13px]">
                    {selLinks.length === 0 && <li className="text-muted">No connections yet.</li>}
                    {selLinks.map((l, i) => {
                      const otherId = endId(l.source) === selected ? endId(l.target) : endId(l.source);
                      const other = nodes[otherId];
                      return (
                        <li key={i} className={l.kind === "co" ? "text-muted" : "text-foreground"}>
                          {l.kind === "relation" ? (
                            <>
                              {nodes[endId(l.source)]?.name}{" "}
                              <span className="text-muted">{endId(l.source) === "self" ? verbForYou(l.label) : l.label}</span>{" "}
                              {endId(l.target) === "self" ? "you" : nodes[endId(l.target)]?.name}
                            </>
                          ) : (
                            <>
                              {other?.name} <span className="font-mono text-[11px] text-faint">{l.label}</span>
                            </>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                  <p className="mt-4 font-mono text-[11px] text-faint">Click a dot to open its connections too.</p>
                </>
              ) : (
                <p className="text-[13px] text-muted">Pick someone or something to start.</p>
              )}
            </aside>
          </div>
        </>
      )}
    </div>
  );
}
