/**
 * The pipeline as a street at night: one house per stage. A house is lit when
 * leads are waiting in it. Every token is one real lead; when its stage
 * changes, it walks past each house in between.
 */
import {
  AlarmClock, Camera, DoorOpen, KeyRound, Mail, MessagesSquare, Phone, ScanEye, Send, Sofa, type LucideIcon,
} from "lucide-react";
import { useAnimate, useReducedMotion } from "motion/react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { type Lead, STAGE_NAMES, STAGES, type Stage } from "./api";
import { cn } from "./ui";

const ICONS: Record<(typeof STAGES)[number], LucideIcon> = {
  harvest: DoorOpen, contact: Phone, vision: Camera, stage: Sofa, review: ScanEye, packet: Mail,
  outreach: Send, followup: AlarmClock, talks: MessagesSquare, won: KeyRound,
};
/** Roof outlines, as points in a 100 by 40 box. */
const ROOFS = [
  "0,40 50,4 100,40", "0,40 0,16 100,16 100,40", "0,40 18,10 82,10 100,40", "0,40 0,8 100,30 100,40",
  "0,40 25,12 50,40 75,12 100,40", "0,40 50,10 100,40", "0,40 0,22 34,22 34,8 66,8 66,22 100,22 100,40",
  "0,40 0,30 100,8 100,40", "0,40 18,10 82,10 100,40", "0,40 50,0 100,40",
];
const JOB_STAGE: Record<string, Stage> = { harvest: "harvest", contacts: "contact", vision: "vision", stage: "stage" };

type Box = { x: number; y: number; w: number; h: number };
type Spot = { x: number; y: number; size: number };

/** Lay a stage's tokens in rows, as large as the house allows. */
function place(box: Box, count: number): Spot[] {
  let size = 40;
  let columns = 1;
  for (; size >= 12; size -= 2) {
    columns = Math.max(1, Math.floor((box.w + 4) / (size + 4)));
    if (Math.ceil(count / columns) * (size + 4) - 4 <= box.h) break;
  }
  return Array.from({ length: count }, (_, i) => ({
    x: box.x + (i % columns) * (size + 4),
    y: box.y + box.h - size - Math.floor(i / columns) * (size + 4),
    size,
  }));
}

/** Houses a lead passes on its way, not counting where it stands now. */
function between(from: Stage, to: Stage): Stage[] {
  const end = STAGES.indexOf(to as (typeof STAGES)[number]);
  const start = STAGES.indexOf(from as (typeof STAGES)[number]);
  if (start < 0 || end < 0) return [];
  return end > start ? STAGES.slice(start + 1, end) : [];
}

type TokenProps = { lead: Lead; spot: Spot; boxes: Map<Stage, Box>; order: number; run: number; dim: boolean; onOpen: (id: number) => void };

function Token({ lead, spot, boxes, order, run, dim, onOpen }: TokenProps) {
  const [scope, animate] = useAnimate<HTMLButtonElement>();
  const still = useReducedMotion();
  const was = useRef<{ stage: Stage; run: number } | null>(null);

  useLayoutEffect(() => {
    const first = was.current === null || was.current.run !== run;
    const from: Stage = first ? "harvest" : was.current!.stage;
    const moved = first || from !== lead.stage;
    was.current = { stage: lead.stage, run };
    if (still || !moved) {
      void animate(scope.current, { x: spot.x, y: spot.y, opacity: 1 }, { duration: still ? 0 : 0.35 });
      return;
    }
    const stops = between(from, lead.stage).flatMap((stage) => {
      const box = boxes.get(stage);
      return box ? [{ x: box.x + box.w / 2 - spot.size / 2, y: box.y + box.h - spot.size }] : [];
    });
    const start = boxes.get("harvest");
    const path = [...(first && start ? [{ x: start.x - 60, y: start.y + start.h - spot.size }] : []), ...stops, spot];
    void animate(
      scope.current,
      {
        x: first ? path.map((p) => p.x) : [null, ...path.map((p) => p.x)],
        y: first ? path.map((p) => p.y) : [null, ...path.map((p) => p.y)],
        opacity: first ? [0, ...path.slice(1).map(() => 1)] : 1,
      },
      { duration: 0.5 + stops.length * 0.16, delay: first ? order * 0.028 : 0, ease: "easeInOut" },
    );
    // Identity of `boxes` changes with layout, which also changes `spot`.
  }, [lead.stage, spot.x, spot.y, spot.size, run, still]);

  const name = `${lead.address}, ${STAGE_NAMES[lead.stage]}`;
  return (
    <button
      ref={scope} type="button" aria-label={name} title={`${lead.address}\n${lead.agent ?? "No agent yet"}`}
      onClick={() => onOpen(lead.id)} style={{ width: spot.size, height: spot.size, opacity: 0 }}
      className={cn(
        "absolute top-0 left-0 cursor-pointer overflow-hidden rounded-full border-2 bg-dusk hover:z-10 hover:border-white",
        lead.follow_due ? "border-[#ff8f8f]" : dim ? "border-white/25" : "border-ink",
      )}
    >
      {lead.thumb && <img src={lead.thumb} alt="" loading="lazy" className={cn("size-full object-cover", dim && "opacity-45 grayscale")} />}
    </button>
  );
}

type StreetProps = { leads: Lead[]; step: string | null; selected: Stage | null; run: number; onSelect: (stage: Stage | null) => void; onOpen: (id: number) => void };

export function Street({ leads, step, selected, run, onSelect, onOpen }: StreetProps) {
  const root = useRef<HTMLDivElement>(null);
  const [boxes, setBoxes] = useState<Map<Stage, Box>>(new Map());

  useEffect(() => {
    const element = root.current;
    if (!element) return;
    const measure = () => {
      const origin = element.getBoundingClientRect();
      setBoxes(new Map([...element.querySelectorAll<HTMLElement>("[data-floor]")].map((floor) => {
        const r = floor.getBoundingClientRect();
        return [floor.dataset.floor as Stage, { x: r.x - origin.x, y: r.y - origin.y, w: r.width, h: r.height }];
      })));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const groups = useMemo(() => {
    const map = new Map<Stage, Lead[]>();
    for (const lead of leads) map.set(lead.stage, [...(map.get(lead.stage) ?? []), lead]);
    return map;
  }, [leads]);

  const working = step ? JOB_STAGE[step] : null;
  const count = (stage: Stage) => groups.get(stage)?.length ?? 0;
  const toggle = (stage: Stage) => onSelect(selected === stage ? null : stage);

  return (
    <div ref={root} className="night relative isolate">
      <ol className="grid grid-cols-2 gap-x-2 gap-y-3 sm:grid-cols-5 lg:grid-cols-10 lg:gap-x-1.5">
        {STAGES.map((stage, i) => {
          const Icon = ICONS[stage];
          const lit = count(stage) > 0;
          return (
            <li key={stage} className="flex flex-col">
              <svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden className="-mb-px h-9 w-full">
                <polygon points={ROOFS[i]} className={lit ? "fill-[#6b4a78]" : "fill-dusk"} />
              </svg>
              <div className={cn("relative flex h-44 flex-col lg:h-56 px-2 pt-2 pb-2 transition-colors duration-700", lit ? "bg-lamp text-ink" : "bg-dusk text-white", selected === stage && "ring-3 ring-white")}>
                <button type="button" aria-pressed={selected === stage} onClick={() => toggle(stage)} className="cursor-pointer text-left after:absolute after:inset-0">
                  <span className="flex items-start justify-between gap-1">
                    <span className="font-wide text-3xl leading-none font-extrabold tabular-nums">{count(stage)}</span>
                    <Icon aria-hidden strokeWidth={1.6} className={cn("size-6", working === stage && "working")} />
                  </span>
                  <span className="mt-1 block text-[15px] leading-tight font-semibold">{STAGE_NAMES[stage]}</span>
                </button>
                <div data-floor={stage} className="mt-2 flex-1" />
              </div>
            </li>
          );
        })}
      </ol>
      <div className="mt-1.5 grid gap-1.5 sm:grid-cols-[1fr_2fr]">
        {(["lost", "filtered"] as const).map((stage) => (
          <div key={stage} className={cn("relative flex h-16 items-center gap-3 bg-[#1a0a1e] px-3 text-white/85", selected === stage && "ring-3 ring-white")}>
            <button type="button" aria-pressed={selected === stage} onClick={() => toggle(stage)} className="shrink-0 cursor-pointer text-left text-[15px] font-semibold after:absolute after:inset-0">
              <span className="tabular-nums">{count(stage)}</span> {STAGE_NAMES[stage].toLowerCase()}
            </button>
            <div data-floor={stage} className="h-7 flex-1" />
          </div>
        ))}
      </div>
      {[...groups].flatMap(([stage, items]) => {
        const box = boxes.get(stage);
        if (!box) return [];
        const spots = place(box, items.length);
        return items.map((lead, i) => (
          <Token key={lead.id} lead={lead} spot={spots[i]} boxes={boxes} order={leads.indexOf(lead)} run={run}
            dim={stage === "filtered" || stage === "lost"} onOpen={onOpen} />
        ));
      })}
    </div>
  );
}
