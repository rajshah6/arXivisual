"use client";

import { useEffect, useRef } from "react";

/**
 * What the stage shows while a paper is on its way: the paper itself, drawn
 * as lines, turning into the things the animations are made of.
 *
 * Everything is one fixed set of strokes. A "figure" is just where those
 * strokes go: the page of a paper, a neural network, a plot, a geometric
 * construction, a strip of film frames, a play button. Moving from one figure
 * to the next sends every stroke to its new place along a slight arc, a few
 * milliseconds after its neighbour, which is how Manim's Transform looks and
 * why this reads as the same hand that drew the videos.
 *
 * The figure follows what the pipeline is really doing:
 *   reading    the page, with the yellow playhead scanning down it
 *   writing    the page becomes network, plot, construction, in turn
 *   rendering  film frames, lit one by one as videos finish
 *   done       the strokes close into a play button
 */
export type ScenePhase = "reading" | "writing" | "rendering" | "done";

type RGB = [number, number, number];
type Stroke = {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  w: number;
  c: RGB;
  a: number;
  /** Rendering figure only: this stroke belongs to the frame being drawn now. */
  live?: boolean;
};

const W = 1600;
const H = 900;
const COUNT = 48;

const INK: RGB = [237, 237, 237];
const BLUE: RGB = [88, 196, 221];
const YELLOW: RGB = [255, 255, 0];
const GREEN: RGB = [131, 193, 103];
const RED: RGB = [252, 98, 85];

const line = (x1: number, y1: number, x2: number, y2: number, w = 6, c: RGB = INK, a = 0.9): Stroke => ({
  x1,
  y1,
  x2,
  y2,
  w,
  c,
  a,
});
const dot = (x: number, y: number, w: number, c: RGB, a = 1): Stroke => line(x, y, x, y, w, c, a);

/** Every figure has exactly COUNT strokes; spare ones wait, invisible, at the centre. */
function fill(strokes: Stroke[]): Stroke[] {
  const out = strokes.slice(0, COUNT);
  while (out.length < COUNT) out.push(dot(W / 2, H / 2, 4, INK, 0));
  return out;
}

/** The first page of a paper: title, authors, abstract, two columns, an equation, a figure. */
function pageFigure(): Stroke[] {
  const s: Stroke[] = [];
  s.push(line(590, 150, 1010, 150, 13), line(680, 188, 920, 188, 13));
  s.push(line(710, 236, 890, 236, 5, INK, 0.55));
  for (let i = 0; i < 4; i++) s.push(line(620, 292 + i * 26, i === 3 ? 860 : 980, 292 + i * 26, 5));

  // Left column, with a displayed equation in the middle of it.
  const L0 = 500;
  const L1 = 780;
  let y = 430;
  for (let i = 0; i < 4; i++, y += 28) s.push(line(L0, y, i === 3 ? 690 : L1, y, 5));
  y += 14;
  for (const [a, b] of [
    [560, 600],
    [614, 626],
    [642, 688],
    [702, 714],
    [730, 762],
  ])
    s.push(line(a, y, b, y, 8, BLUE));
  y += 42;
  for (let i = 0; i < 6; i++, y += 28) s.push(line(L0, y, i === 5 ? 640 : L1, y, 5));

  // Right column: a figure, then text.
  const R0 = 820;
  const R1 = 1100;
  s.push(line(R0, 430, R1, 430, 4, INK, 0.6), line(R1, 430, R1, 590, 4, INK, 0.6));
  s.push(line(R1, 590, R0, 590, 4, INK, 0.6), line(R0, 590, R0, 430, 4, INK, 0.6));
  const curve = [
    [850, 560],
    [900, 548],
    [950, 512],
    [1000, 470],
    [1040, 456],
    [1072, 452],
  ];
  for (let i = 0; i < curve.length - 1; i++)
    s.push(line(curve[i][0], curve[i][1], curve[i + 1][0], curve[i + 1][1], 6, YELLOW));
  y = 628;
  for (let i = 0; i < 7; i++, y += 28) s.push(line(R0, y, i === 6 ? 980 : R1, y, 5));
  return fill(s);
}

/** A small neural network: three layers, fully connected. */
function networkFigure(): Stroke[] {
  const layer = (x: number, n: number, gap: number) =>
    Array.from({ length: n }, (_, i) => [x, H / 2 + (i - (n - 1) / 2) * gap] as const);
  const a = layer(470, 4, 150);
  const b = layer(800, 5, 128);
  const c = layer(1130, 3, 170);
  const s: Stroke[] = [];
  for (const p of a) for (const q of b) s.push(line(p[0], p[1], q[0], q[1], 3, INK, 0.26));
  for (const p of b) for (const q of c) s.push(line(p[0], p[1], q[0], q[1], 3, INK, 0.26));
  for (const p of a) s.push(dot(p[0], p[1], 34, BLUE));
  for (const p of b) s.push(dot(p[0], p[1], 34, INK));
  for (const p of c) s.push(dot(p[0], p[1], 34, YELLOW));
  return fill(s);
}

/** Axes with two curves and a marked point. */
function plotFigure(): Stroke[] {
  const s: Stroke[] = [];
  const x0 = 400;
  const x1 = 1220;
  const yb = 690;
  s.push(line(x0 - 30, yb, x1, yb, 5), line(x0, yb + 30, x0, 190, 5));
  for (let i = 1; i <= 6; i++) s.push(line(x0 + i * 120, yb - 9, x0 + i * 120, yb + 9, 4, INK, 0.7));

  const bell = (t: number) => yb - 430 * Math.exp(-Math.pow((t - 0.42) / 0.17, 2));
  const rise = (t: number) => yb - 30 - 330 / (1 + Math.exp(-(t - 0.62) * 13));
  const span = x1 - x0 - 60;
  const N1 = 22;
  for (let i = 0; i < N1; i++) {
    const t0 = i / N1;
    const t1 = (i + 1) / N1;
    s.push(line(x0 + 30 + t0 * span, bell(t0), x0 + 30 + t1 * span, bell(t1), 7, BLUE));
  }
  const N2 = 14;
  for (let i = 0; i < N2; i++) {
    const t0 = i / N2;
    const t1 = (i + 1) / N2;
    s.push(line(x0 + 30 + t0 * span, rise(t0), x0 + 30 + t1 * span, rise(t1), 7, YELLOW));
  }
  const px = x0 + 30 + 0.42 * span;
  for (let i = 0; i < 3; i++) s.push(line(px, yb - 20 - i * 130, px, yb - 90 - i * 130, 3, INK, 0.5));
  s.push(dot(px, bell(0.42), 26, RED));
  return fill(s);
}

/** Compass-and-ruler: a circle, an inscribed triangle, a radius, a tangent vector. */
function constructionFigure(): Stroke[] {
  const s: Stroke[] = [];
  const cx = 800;
  const cy = 450;
  const r = 270;
  const at = (deg: number, rad = r) =>
    [cx + rad * Math.cos((deg * Math.PI) / 180), cy - rad * Math.sin((deg * Math.PI) / 180)] as const;
  const SEG = 28;
  for (let i = 0; i < SEG; i++) {
    const p = at((i * 360) / SEG);
    const q = at(((i + 1) * 360) / SEG);
    s.push(line(p[0], p[1], q[0], q[1], 6, BLUE));
  }
  const tri = [at(90), at(210), at(330)];
  for (let i = 0; i < 3; i++) s.push(line(tri[i][0], tri[i][1], tri[(i + 1) % 3][0], tri[(i + 1) % 3][1], 6));
  const p = at(35);
  s.push(line(cx, cy, p[0], p[1], 6, YELLOW));
  // Tangent at p, drawn as a vector with Manim's solid-looking tip.
  const tx = -Math.sin((35 * Math.PI) / 180);
  const ty = -Math.cos((35 * Math.PI) / 180);
  const tip = [p[0] + tx * 230, p[1] + ty * 230] as const;
  s.push(line(p[0], p[1], tip[0], tip[1], 6, GREEN));
  s.push(line(tip[0], tip[1], tip[0] - tx * 40 - ty * 22, tip[1] - ty * 40 + tx * 22, 6, GREEN));
  s.push(line(tip[0], tip[1], tip[0] - tx * 40 + ty * 22, tip[1] - ty * 40 - tx * 22, 6, GREEN));
  for (let i = 0; i < 4; i++) {
    const u = at(i * 8.75, 70);
    const v = at((i + 1) * 8.75, 70);
    s.push(line(u[0], u[1], v[0], v[1], 4, YELLOW, 0.8));
  }
  s.push(dot(cx, cy, 20, INK), dot(p[0], p[1], 22, YELLOW));
  for (const q of tri) s.push(dot(q[0], q[1], 16, INK));
  return fill(s);
}

/** Five film frames. Finished ones are lit, the next one is being drawn, the rest wait. */
function filmFigure(done: number, total: number): Stroke[] {
  const FRAMES = 5;
  const finished = total > 0 ? Math.min(FRAMES, Math.floor((done / total) * FRAMES)) : 0;
  const fw = 236;
  const fh = 133;
  const gap = 34;
  const left = (W - (FRAMES * fw + (FRAMES - 1) * gap)) / 2;
  const top = (H - fh) / 2;
  const tints: RGB[] = [BLUE, YELLOW, GREEN, RED, BLUE];
  const s: Stroke[] = [];
  s.push(line(left - 40, top - 46, W - left + 40, top - 46, 3, INK, 0.3));
  s.push(line(left - 40, top + fh + 46, W - left + 40, top + fh + 46, 3, INK, 0.3));
  for (let i = 0; i < FRAMES; i++) {
    const x = left + i * (fw + gap);
    const isDone = i < finished;
    const isLive = i === finished;
    const edge: RGB = isLive ? YELLOW : INK;
    const ea = isDone ? 0.95 : isLive ? 1 : 0.22;
    const live = isLive || undefined;
    s.push({ ...line(x, top, x + fw, top, 5, edge, ea), live });
    s.push({ ...line(x + fw, top, x + fw, top + fh, 5, edge, ea), live });
    s.push({ ...line(x + fw, top + fh, x, top + fh, 5, edge, ea), live });
    s.push({ ...line(x, top + fh, x, top), w: 5, c: edge, a: ea, live });
    // A different little drawing in each frame.
    const ia = isDone ? 1 : isLive ? 0.9 : 0;
    const c = tints[i];
    const mx = x + fw / 2;
    const my = top + fh / 2;
    const inner: Stroke[] =
      i % 3 === 0
        ? [
            line(mx - 70, my + 26, mx - 24, my - 6, 6, c, ia),
            line(mx - 24, my - 6, mx + 22, my + 12, 6, c, ia),
            line(mx + 22, my + 12, mx + 70, my - 30, 6, c, ia),
            dot(mx + 70, my - 30, 16, INK, ia),
          ]
        : i % 3 === 1
          ? [
              dot(mx - 56, my, 26, c, ia),
              line(mx - 34, my, mx + 30, my, 5, INK, ia),
              dot(mx + 56, my, 26, c, ia),
              line(mx - 56, my + 34, mx + 56, my + 34, 4, INK, ia * 0.5),
            ]
          : [
              line(mx - 60, my + 32, mx - 60, my - 32, 5, INK, ia),
              line(mx - 60, my + 32, mx + 64, my + 32, 5, INK, ia),
              line(mx - 40, my + 14, mx + 4, my - 12, 6, c, ia),
              line(mx + 4, my - 12, mx + 52, my - 26, 6, c, ia),
            ];
    for (const st of inner) s.push({ ...st, live });
  }
  return fill(s);
}

/** A play button: where every stroke ends up when the paper is ready. */
function playFigure(): Stroke[] {
  const s: Stroke[] = [];
  const cx = W / 2;
  const cy = H / 2;
  const r = 150;
  const SEG = 40;
  for (let i = 0; i < SEG; i++) {
    const a0 = (i / SEG) * Math.PI * 2;
    const a1 = ((i + 1) / SEG) * Math.PI * 2;
    s.push(line(cx + r * Math.cos(a0), cy + r * Math.sin(a0), cx + r * Math.cos(a1), cy + r * Math.sin(a1), 8, INK, 1));
  }
  const tri = [
    [cx - 42, cy - 66],
    [cx + 76, cy],
    [cx - 42, cy + 66],
  ];
  for (let i = 0; i < 3; i++)
    s.push(line(tri[i][0], tri[i][1], tri[(i + 1) % 3][0], tri[(i + 1) % 3][1], 10, YELLOW, 1));
  return fill(s);
}

const WRITING = [networkFigure, plotFigure, constructionFigure];

const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const mix = (a: number, b: number, t: number) => a + (b - a) * t;

/** One stroke part-way between two figures. Endpoints travel on a shallow arc. */
function between(from: Stroke, to: Stroke, t: number): Stroke {
  const e = ease(t);
  const bow = Math.sin(Math.PI * e) * 0.16;
  const arc = (ax: number, ay: number, bx: number, by: number) =>
    [mix(ax, bx, e) - (by - ay) * bow, mix(ay, by, e) + (bx - ax) * bow] as const;
  const p = arc(from.x1, from.y1, to.x1, to.y1);
  const q = arc(from.x2, from.y2, to.x2, to.y2);
  return {
    x1: p[0],
    y1: p[1],
    x2: q[0],
    y2: q[1],
    w: mix(from.w, to.w, e),
    c: [mix(from.c[0], to.c[0], e), mix(from.c[1], to.c[1], e), mix(from.c[2], to.c[2], e)],
    a: mix(from.a, to.a, e),
    live: to.live,
  };
}

export function PaperScene({
  phase,
  done = 0,
  total = 0,
  quick = false,
}: {
  phase: ScenePhase;
  /** Videos finished and expected, for the film frames. */
  done?: number;
  total?: number;
  /** The five-second demo run: shorter moves, faster turns. */
  quick?: boolean;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  // The latest props, read by the frame loop without restarting it.
  const want = useRef({ phase, done, total, quick });
  useEffect(() => {
    want.current = { phase, done, total, quick };
  }, [phase, done, total, quick]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;

    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let raf = 0;
    let key = "";
    // Every stroke starts closed up at the left end of its line on the page,
    // so the first thing that happens is the paper being written out.
    let from: Stroke[] = pageFigure().map((s) => ({ ...s, x2: s.x1, y2: s.y1, a: 0 }));
    let to: Stroke[] = from;
    let now: Stroke[] = from;
    let movedAt = 0;
    let turnedAt = 0;
    let turn = 0;
    let scanFrom = 0;

    function size() {
      if (!canvas) return;
      const box = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.round(box.width * dpr));
      canvas.height = Math.max(1, Math.round(box.height * dpr));
    }
    size();
    const observer = new ResizeObserver(size);
    observer.observe(canvas);

    function target(time: number): Stroke[] | null {
      const w = want.current;
      const period = w.quick ? 1150 : 4600;
      if (w.phase === "writing") {
        if (!key.startsWith("writing")) turnedAt = time;
        else if (time - turnedAt > period) {
          turnedAt = time;
          turn += 1;
        }
      }
      const next =
        w.phase === "reading"
          ? "page"
          : w.phase === "writing"
            ? `writing:${turn % WRITING.length}`
            : w.phase === "rendering"
              ? `film:${w.total > 0 ? Math.min(5, Math.floor((w.done / w.total) * 5)) : 0}`
              : "play";
      if (next === key) return null;
      if (next === "page") scanFrom = time + (w.quick ? 380 : 700);
      key = next;
      if (next === "page") return pageFigure();
      if (next.startsWith("writing")) return WRITING[turn % WRITING.length]();
      if (next.startsWith("film")) return filmFigure(w.done, w.total);
      return playFigure();
    }

    function draw(time: number) {
      if (!canvas || !ctx) return;
      const next = target(time);
      if (next) {
        from = now;
        to = next;
        movedAt = time;
      }
      const w = want.current;
      const span = still ? 1 : w.quick ? 520 : 950;
      const stagger = still ? 0 : w.quick ? 4 : 11;
      now = to.map((s, i) =>
        between(from[i], s, still ? 1 : Math.max(0, Math.min(1, (time - movedAt - i * stagger) / span))),
      );

      const k = canvas.width / W;
      ctx.setTransform(k, 0, 0, k, 0, 0);
      ctx.clearRect(0, 0, W, H);
      ctx.lineCap = "round";

      // Reading: the playhead scans down the page; what it has passed is
      // read (bright), what it is on turns blue, the rest is still dim.
      const reading = key === "page" && !still;
      const settled = time - movedAt > span + COUNT * stagger;
      const sweep = w.quick ? 850 : 2600;
      const scanT = reading && time > scanFrom ? ((time - scanFrom) % (sweep + 500)) / sweep : -1;
      const scanY = scanT >= 0 && scanT <= 1 ? 120 + ease(scanT) * 720 : -1;

      for (const s of now) {
        let alpha = s.a;
        let c = s.c;
        if (reading && settled) {
          const y = (s.y1 + s.y2) / 2;
          if (scanY < 0) alpha *= scanT > 1 ? 1 : 0.42;
          else if (Math.abs(y - scanY) < 24) c = BLUE;
          else if (y > scanY) alpha *= 0.42;
        }
        if (s.live && !still) alpha *= 0.72 + 0.28 * Math.sin(time / 240);
        if (alpha < 0.012) continue;
        ctx.strokeStyle = `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${alpha})`;
        ctx.lineWidth = Math.max(s.w, 1.1 / k);
        ctx.beginPath();
        ctx.moveTo(s.x1, s.y1);
        ctx.lineTo(s.x2 + 0.01, s.y2);
        ctx.stroke();
      }

      if (scanY >= 0 && settled) {
        ctx.strokeStyle = "rgb(255,255,0)";
        ctx.lineWidth = Math.max(3, 1.1 / k);
        ctx.beginPath();
        ctx.moveTo(452, scanY);
        ctx.lineTo(1148, scanY);
        ctx.stroke();
      }

      if (!still) raf = requestAnimationFrame(draw);
    }

    if (still) {
      // No motion: show each figure as it is, and redraw only when it changes.
      const tick = window.setInterval(() => draw(performance.now()), 400);
      draw(performance.now());
      return () => {
        window.clearInterval(tick);
        observer.disconnect();
      };
    }

    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
    };
  }, []);

  return <canvas ref={canvasRef} aria-hidden className="absolute inset-0 h-full w-full" />;
}
