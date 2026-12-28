import { Minus, Plus } from "lucide-react";
import { type PointerEvent, type WheelEvent, useCallback, useEffect, useRef, useState } from "react";
import { Button, cn } from "./ui";

export type Focus = { box: number[]; at: number } | null;
type View = { zoom: number; x: number; y: number };
const WHOLE: View = { zoom: 1, x: 0.5, y: 0.5 };
const MAX = 6;

/** Full-size before and after with a shared zoom. Drag the handle to compare, drag the photo to pan. */
export function Viewer({ before, after, room, holdBefore, focus }: { before: string; after: string; room: string; holdBefore: boolean; focus: Focus }) {
  const frame = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [ratio, setRatio] = useState(1.5);
  const [at, setAt] = useState(50);
  const [view, setView] = useState<View>(WHOLE);
  const drag = useRef<{ kind: "split" | "pan"; x: number; y: number; from: View; moved: boolean } | null>(null);

  useEffect(() => {
    const watch = new ResizeObserver(([entry]) => setSize({ w: entry.contentRect.width, h: entry.contentRect.height }));
    watch.observe(frame.current!);
    return () => watch.disconnect();
  }, []);
  useEffect(() => { setView(WHOLE); setAt(50); }, [after]);

  // The photo at 100% fits inside the frame; zoom scales it around a point given in photo fractions.
  const fit = Math.min(size.w, size.h * ratio);
  const width = fit * view.zoom, height = width / ratio;
  const clamp = useCallback((next: View): View => {
    const zoom = Math.min(MAX, Math.max(1, next.zoom));
    const half = (frameSide: number, side: number) => (side <= frameSide ? 0.5 : frameSide / side / 2);
    const w = fit * zoom, h = w / ratio, hx = half(size.w, w), hy = half(size.h, h);
    return { zoom, x: Math.min(1 - hx, Math.max(hx, next.x)), y: Math.min(1 - hy, Math.max(hy, next.y)) };
  }, [fit, ratio, size]);

  const left = size.w / 2 - view.x * width, top = size.h / 2 - view.y * height;
  const zoomTo = useCallback((zoom: number, px?: number, py?: number) => setView((v) => {
    const w = fit * v.zoom, h = w / ratio, cx = px ?? size.w / 2, cy = py ?? size.h / 2;
    // Keep the photo point under the cursor where it is.
    const fx = v.x + (cx - size.w / 2) / w, fy = v.y + (cy - size.h / 2) / h;
    const z = Math.min(MAX, Math.max(1, zoom));
    return clamp({ zoom: z, x: fx - (cx - size.w / 2) / (fit * z), y: fy - (cy - size.h / 2) / ((fit * z) / ratio) });
  }), [clamp, fit, ratio, size]);

  useEffect(() => {
    if (!focus) return;
    const [x0, y0, x1, y1] = focus.box.map((n) => n / 1000);
    setView(clamp({ zoom: Math.min(4, 0.55 / Math.max(x1 - x0, y1 - y0)), x: (x0 + x1) / 2, y: (y0 + y1) / 2 }));
    setAt(50);
  }, [focus, clamp]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || (e.target as HTMLElement).closest("input,textarea,[role=menu],[role=listbox]")) return;
      if (e.key === "+" || e.key === "=") zoomTo(view.zoom * 1.5);
      else if (e.key === "-") zoomTo(view.zoom / 1.5);
      else if (e.key === "0") setView(WHOLE);
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [view.zoom, zoomTo]);

  const place = (e: { clientX: number; clientY: number }) => {
    const box = frame.current!.getBoundingClientRect();
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };
  const down = (e: PointerEvent) => {
    if (e.button !== 0) return;
    const handle = !!(e.target as HTMLElement).closest("[data-split]");
    drag.current = { kind: handle || view.zoom === 1 ? "split" : "pan", x: e.clientX, y: e.clientY, from: view, moved: false };
    frame.current!.setPointerCapture(e.pointerId);
  };
  const move = (e: PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    if (Math.abs(e.clientX - d.x) + Math.abs(e.clientY - d.y) > 4) d.moved = true;
    if (!d.moved) return;
    if (d.kind === "split") setAt(Math.min(100, Math.max(0, ((place(e).x - Math.max(0, left)) / Math.min(size.w, width)) * 100)));
    else setView(clamp({ zoom: d.from.zoom, x: d.from.x - (e.clientX - d.x) / width, y: d.from.y - (e.clientY - d.y) / height }));
  };
  const up = () => { drag.current = null; };
  const wheel = (e: WheelEvent) => { const p = place(e); zoomTo(view.zoom * Math.exp(-e.deltaY * 0.0025), p.x, p.y); };

  const split = Math.max(0, left) + (Math.min(size.w, width) * at) / 100;
  const cut = holdBefore ? size.w : split;
  const photo = { left, top, width, height };
  return (
    <div ref={frame} onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} onWheel={wheel}
      onDoubleClick={(e) => { const p = place(e); view.zoom > 1 ? setView(WHOLE) : zoomTo(2.5, p.x, p.y); }}
      className={cn("relative h-full min-h-0 touch-none overflow-hidden select-none", view.zoom > 1 ? "cursor-grab active:cursor-grabbing" : "cursor-ew-resize")}>
      <img src={after} alt={`${room}, virtually staged`} draggable={false} className="absolute max-w-none" style={photo} />
      <div className="absolute inset-0" style={{ clipPath: `inset(0 ${size.w - cut}px 0 0)` }}>
        <img src={before} alt={`${room} as listed, empty`} draggable={false} className="absolute max-w-none" style={photo}
          onLoad={(e) => setRatio(e.currentTarget.naturalWidth / e.currentTarget.naturalHeight)} />
      </div>
      {!holdBefore && (
        <div data-split role="slider" tabIndex={0} aria-label="Compare photos" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(at)}
          onKeyDown={(e) => {
            const step = e.key === "ArrowLeft" ? -5 : e.key === "ArrowRight" ? 5 : 0;
            if (step) { e.stopPropagation(); e.nativeEvent.stopImmediatePropagation(); setAt(Math.min(100, Math.max(0, at + step))); }
          }}
          className="absolute inset-y-0 grid w-11 -translate-x-1/2 cursor-ew-resize place-items-center before:absolute before:inset-y-0 before:left-1/2 before:w-0.5 before:-translate-x-1/2 before:bg-white" style={{ left: split }}>
          <span className="relative grid size-11 place-items-center rounded-full bg-white text-ink shadow-lg">
            <svg viewBox="0 0 24 24" className="size-5" aria-hidden><path d="M9 6 3 12l6 6M15 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2.4" /></svg>
          </span>
        </div>
      )}
      <span className="pointer-events-none absolute bottom-3 left-3 rounded bg-ink px-2 py-1 text-sm text-white">Current photo</span>
      {!holdBefore && <span className="pointer-events-none absolute right-3 bottom-3 rounded bg-ink px-2 py-1 text-sm text-white">Virtually staged</span>}
      <div className="absolute top-3 right-3 flex items-center gap-1 rounded-lg bg-ink p-1 text-white" onPointerDown={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
        <Button look="night" size="icon" className="min-h-9 w-9 bg-transparent" aria-label="Zoom out" disabled={view.zoom <= 1} onClick={() => zoomTo(view.zoom / 1.5)}><Minus /></Button>
        <button type="button" className="min-w-14 cursor-pointer text-sm font-semibold tabular-nums" aria-label="Show the whole photo" onClick={() => setView(WHOLE)}>{Math.round(view.zoom * 100)}%</button>
        <Button look="night" size="icon" className="min-h-9 w-9 bg-transparent" aria-label="Zoom in" disabled={view.zoom >= MAX} onClick={() => zoomTo(view.zoom * 1.5)}><Plus /></Button>
      </div>
    </div>
  );
}
