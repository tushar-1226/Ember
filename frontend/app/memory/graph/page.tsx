"use client";

/**
 * Facts grouped around their categories. Monochrome like the rest of the app:
 * category hubs are drawn in full ink and labelled, facts in a muted grey that
 * show their text on hover, and nothing moves once the layout settles.
 */

import { useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { getMemoryGraph } from "@/lib/api";

const ForceGraph2D = dynamic(() => import("react-force-graph-2d"), { ssr: false });

type Node = { id: string; label: string; category: string; val: number; group: "fact" | "category"; x?: number; y?: number };
type GraphData = { nodes: Node[]; links: { source: string; target: string; value: number }[] };

function cssVar(name: string, fallback: string) {
  if (typeof window === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

export default function GraphPage() {
  const [data, setData] = useState<GraphData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [width, setWidth] = useState(0);
  const boxRef = useRef<HTMLDivElement>(null);
  // Canvas can't use CSS classes, so read the theme's ink once. The graph only
  // draws on the client, so the server's fallback values are never shown.
  const [ink] = useState(() => ({
    fg: cssVar("--color-foreground", "#fafafa"),
    muted: cssVar("--color-muted", "#a1a1a1"),
    line: cssVar("--color-border", "#262626"),
  }));

  useEffect(() => {
    getMemoryGraph()
      .then(setData)
      .catch(() => setError("Couldn't load the memory graph."));
  }, []);

  // The graph sizes itself to the window unless told otherwise; follow the box.
  useEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, [data]);

  if (error) return <p className="text-[14px] text-muted">{error}</p>;
  if (!data) return <p className="font-mono text-[12px] text-faint">Loading</p>;

  if (data.nodes.length === 0) {
    return (
      <div className="rounded-2xl border border-border-soft bg-surface p-8 text-muted">
        No memories yet.{" "}
        <Link href="/reflect" className="text-foreground underline-offset-4 hover:underline">
          Start a chat
        </Link>{" "}
        and the graph fills in as Ember learns.
      </div>
    );
  }

  const facts = data.nodes.filter((n) => n.group === "fact").length;
  const categories = data.nodes.length - facts;

  return (
    <div>
      <p className="font-mono text-[11px] text-faint">
        {facts} facts in {categories} {categories === 1 ? "category" : "categories"} · hover a dot to read it, scroll to zoom
      </p>
      <div ref={boxRef} className="mt-3 h-[600px] overflow-hidden rounded-2xl border border-border-soft bg-surface">
        {width > 0 && (
          <ForceGraph2D
            graphData={data}
            width={width}
            height={600}
            backgroundColor="rgba(0,0,0,0)"
            nodeLabel="label"
            nodeRelSize={4}
            linkColor={() => ink.line}
            cooldownTicks={120}
            nodeCanvasObject={(obj, ctx, scale) => {
              const node = obj as Node;
              const isHub = node.group === "category";
              const r = isHub ? 5 : 3;
              ctx.beginPath();
              ctx.arc(node.x ?? 0, node.y ?? 0, r, 0, 2 * Math.PI);
              ctx.fillStyle = isHub ? ink.fg : ink.muted;
              ctx.fill();
              if (isHub) {
                const size = 12 / scale;
                ctx.font = `${size}px ui-monospace, monospace`;
                ctx.fillStyle = ink.fg;
                ctx.textAlign = "center";
                ctx.fillText(node.label, node.x ?? 0, (node.y ?? 0) + r + size + 2 / scale);
              }
            }}
          />
        )}
      </div>
    </div>
  );
}
