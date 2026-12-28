import { Armchair, Check as Tick, CircleHelp, Eye, Image, Minus, X } from "lucide-react";
import { useEffect, useState } from "react";
import { type Act, type Check, getLead, type Lead, type LeadDetail, money } from "./api";
import { FocusScreen, Key, step, useKeys } from "./Focus";
import { roomName } from "./LeadPanel";
import { Button, cn } from "./ui";
import { type Focus, Viewer } from "./Viewer";

const REASONS = [
  { value: "structure", label: "The house changed or a path is blocked" },
  { value: "scale", label: "Furniture is the wrong size" },
  { value: "other", label: "It looks fake or something else is off" },
];
const ICONS = {
  pass: { icon: Tick, tone: "text-pool", say: "Passed" }, fail: { icon: X, tone: "text-rust", say: "Problem" },
  look: { icon: Eye, tone: "text-ink", say: "Take a look" }, unsure: { icon: CircleHelp, tone: "text-soft", say: "Not checked" },
  none: { icon: Minus, tone: "text-soft", say: "None in this photo" },
};

/** The verdict in one sentence, then one line per thing to look at. */
function Checklist({ checks, flag, onFocus }: { checks: Check[]; flag: string | null; onFocus: (box: number[]) => void }) {
  if (!checks.length) return <p className="rounded-lg bg-page px-4 py-3">{flag ? `An older check said: ${flag}.` : "This photo was staged before the checklist existed. Compare it closely."}</p>;
  const failed = checks.filter((c) => c.state === "fail").length;
  const open = checks.filter((c) => c.state === "look" || c.state === "unsure").length;
  return (
    <>
      <p className={cn("text-lg font-semibold", failed > 0 && "text-rust")}>
        {failed ? `The check found ${failed === 1 ? "a problem" : `${failed} problems`}.` : open ? `Nothing failed. ${open === 1 ? "One thing needs" : `${open} things need`} your eye.` : "The house looks unchanged."}
      </p>
      <ul className="mt-2 divide-y divide-line border-y border-line">
        {checks.map((c) => {
          const { icon: Icon, tone, say } = ICONS[c.state];
          return (
            <li key={c.key} className="flex gap-3 py-1.5 text-[15px]">
              <Icon className={cn("mt-0.5 size-[18px] shrink-0", tone)} aria-label={say} />
              <div className="min-w-0 flex-1">
                <span className={cn(c.state === "fail" && "font-semibold")}>{c.label}</span>
                {c.note && <span className={cn("block", c.state === "fail" ? "text-rust" : "text-soft")}>{c.note}</span>}
                {c.state === "none" && <span className="text-soft">, none in this photo</span>}
              </div>
              {c.box && <button type="button" className="cursor-pointer self-start font-semibold underline underline-offset-3" onClick={() => onFocus(c.box!)}>Show me</button>}
            </li>
          );
        })}
      </ul>
    </>
  );
}

type DeskProps = { leads: Lead[]; rendering: number[]; start: number | null; version: number; act: Act; onClose: () => void; onDetails: (id: number) => void };
export function ReviewDesk({ leads, rendering, start, version, act, onClose, onDetails }: DeskProps) {
  // Leads keep their place for the whole sitting, including ones that are rendering again.
  const [order, setOrder] = useState<number[]>([]);
  const [current, setCurrent] = useState<number | null>(start);
  const [detail, setDetail] = useState<LeadDetail | null>(null);
  const [panel, setPanel] = useState<"" | "reject" | "look" | "photo">("");
  const [hold, setHold] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sure, setSure] = useState(false);
  const [focus, setFocus] = useState<Focus>(null);
  const [undone, setUndone] = useState<number | null>(null); // the last approval, which U takes back
  const [asked, setAsked] = useState<number[]>([]);

  const live = (l: Lead) => l.stage === "review" || rendering.includes(l.id) || (asked.includes(l.id) && ["stage", "review"].includes(l.stage));
  const known = new Map(leads.filter(live).map((l) => [l.id, l]));
  useEffect(() => {
    setOrder((now) => {
      const waiting = [...known.values()].sort((a, b) => Number(a.status !== "staged") - Number(b.status !== "staged"));
      return [...now.filter((id) => known.has(id)), ...waiting.filter((l) => !now.includes(l.id)).map((l) => l.id)];
    });
  }, [leads, rendering, asked]); // eslint-disable-line react-hooks/exhaustive-deps
  const ids = order.filter((id) => known.has(id));
  const id = current !== null && known.has(current) ? current : ids[0] ?? null;
  const lead = id === null ? null : known.get(id)!;

  useEffect(() => { setPanel(""); setSure(false); setFocus(null); setHold(false); }, [id, lead?.staged]);
  useEffect(() => {
    if (id === null) return;
    let mine = true;
    getLead(id).then((next) => mine && setDetail(next), () => mine && setDetail(null));
    return () => { mine = false; };
  }, [id, version]);
  // Load the next photos early so moving on is instant.
  const after = step(ids, id, 1);
  useEffect(() => {
    const next = after === null ? null : known.get(after);
    for (const src of [next?.staged, next?.before]) if (src) new window.Image().src = src;
  }, [after]); // eslint-disable-line react-hooks/exhaustive-deps

  const working = !!lead && rendering.includes(lead.id);
  const ready = !!lead && lead.status === "staged" && !working && !busy;
  const failed = lead?.checks.some((c) => c.state === "fail") ?? false;
  const go = (by: number) => setCurrent(step(ids, id, by));
  const run = async (name: string, body: object, move: boolean, undo?: () => void) => {
    if (!lead || busy) return;
    const next = step(ids, lead.id, 1);
    setBusy(true);
    if (name === "restage") setAsked((now) => [...now, lead.id]);
    if (await act(`/api/leads/${lead.id}/${name}`, body, undo)) {
      setPanel("");
      setCurrent(move ? next : lead.id);
    }
    setBusy(false);
  };
  const approve = () => {
    if (!ready || !lead) return;
    if (failed && !sure) return setSure(true);
    setUndone(lead.id);
    void run("approve", { anyway: sure }, true, () => undo(lead.id));
  };
  const undo = (id: number | null) => {
    if (id === null) return;
    setUndone(null);
    void act(`/api/leads/${id}/unapprove`).then((ok) => { if (ok) setCurrent(id); });
  };
  const open = (name: typeof panel) => { if (lead && !working) setPanel((now) => (now === name ? "" : name)); };
  const again = (reason: string) => run("restage", { reason }, true);

  useKeys({
    a: approve, r: () => open("reject"), f: () => open("look"), u: () => undo(undone), p: () => open("photo"), ArrowRight: () => go(1), ArrowLeft: () => go(-1),
    ...(panel === "reject" ? { ...Object.fromEntries(REASONS.map((r, i) => [String(i + 1), () => void again(r.value)])), "4": () => void run("reject", { reason: "other" }, true) } : {}),
  });
  useEffect(() => {
    const set = (on: boolean) => (e: KeyboardEvent) => { if (e.key.toLowerCase() === "b" && !(e.target as HTMLElement).closest("input,textarea")) setHold(on); };
    const down = set(true), up = set(false), off = () => setHold(false);
    addEventListener("keydown", down); addEventListener("keyup", up); addEventListener("blur", off);
    return () => { removeEventListener("keydown", down); removeEventListener("keyup", up); removeEventListener("blur", off); };
  }, []);

  if (!lead) {
    return (
      <FocusScreen title="Review" note="" place="" canMove={false} onPrev={() => {}} onNext={() => {}} onClose={onClose}
        rail={<><p className="text-lg font-semibold">All photos are reviewed.</p><Button className="mt-4" onClick={onClose}>Back to the desk</Button></>}>
        <div className="grid h-full place-items-center p-6 text-center text-white"><p className="font-wide text-3xl font-bold">Nothing left to review</p></div>
      </FocusScreen>
    );
  }
  const info = detail?.id === lead.id ? detail : null;
  const option = "flex w-full cursor-pointer items-center gap-3 rounded-lg border border-line px-3 py-2 text-left text-[15px] hover:bg-page disabled:opacity-45";
  return (
    <FocusScreen title={lead.address} note={`${roomName(lead.room)}, ${money(lead.price)}${lead.look ? `, ${lead.look.toLowerCase()}` : ""}`}
      place={`${ids.indexOf(lead.id) + 1} of ${ids.length}`} canMove={ids.length > 1} onPrev={() => go(-1)} onNext={() => go(1)} onClose={onClose}
      rail={
        <>
          {working ? (
            <div role="status"><p className="text-lg font-semibold">Rendering a new version</p><p className="mt-1 text-soft">About a minute. It comes back here when it's done, so you can move on to the next one.</p></div>
          ) : lead.status === "rejected" ? (
            <p className="rounded-lg bg-page px-4 py-3">You rejected this render. Pick what to change and it renders again.</p>
          ) : lead.status !== "staged" ? (
            <p className="rounded-lg bg-page px-4 py-3">{lead.error ? `The last render didn't finish: ${lead.error}` : "This one is waiting for a new render."}</p>
          ) : <Checklist checks={lead.checks} flag={lead.qc_flag} onFocus={(box) => setFocus({ box, at: Date.now() })} />}
          {lead.held && <p className="mt-3 rounded-lg bg-page px-4 py-3">On hold: this agent {lead.held}. You can review it, but it can't be sent yet.</p>}

          <div className="mt-5 grid gap-2">
            {lead.status === "staged" && !working && (
              <>
                {sure && <p role="alert" className="text-rust">The check found a problem. Approve anyway if you looked and it's fine.</p>}
                <Button look="lamp" className="min-h-12 text-base" disabled={!ready} onClick={approve}>{sure ? "Approve anyway" : "Approve"} <Key>A</Key></Button>
              </>
            )}
            {!working && (
              <>
                <Button look="line" aria-expanded={panel === "reject"} disabled={busy} onClick={() => open("reject")}><X /> {lead.status === "staged" ? "Reject" : "Render again"} <Key>R</Key></Button>
                {panel === "reject" && (
                  <div className="grid gap-1.5 pb-2">
                    <p className="text-[15px] text-soft">What's wrong? It renders again with that fixed, for about 10 cents.</p>
                    {REASONS.map((r, i) => <button key={r.value} type="button" className={option} disabled={busy} onClick={() => again(r.value)}>{r.label} <Key>{i + 1}</Key></button>)}
                    {lead.status === "staged" && <button type="button" className={option} disabled={busy} onClick={() => run("reject", { reason: "other" }, true)}>Reject without a new render <Key>4</Key></button>}
                  </div>
                )}
                <Button look="line" aria-expanded={panel === "look"} disabled={busy} onClick={() => open("look")}><Armchair /> Different furniture <Key>F</Key></Button>
                {panel === "look" && (
                  <div className="grid gap-1.5 pb-2">
                    <button type="button" className={option} disabled={busy} onClick={() => run("restage", { reason: "style" }, false)}><span className="font-semibold">Choose for me</span></button>
                    {info?.looks.map((l) => (
                      <button key={l.id} type="button" className={option} disabled={busy} onClick={() => run("restage", { look: l.id }, false)}>
                        <span><span className="font-semibold">{l.name}{l.current && " (now)"}</span><span className="line-clamp-2 text-soft">{l.about}</span></span>
                      </button>
                    ))}
                  </div>
                )}
                <Button look="line" aria-expanded={panel === "photo"} disabled={busy} onClick={() => open("photo")}><Image /> Another photo <Key>P</Key></Button>
                {panel === "photo" && (info?.rooms.length ? (
                  <div className="grid grid-cols-2 gap-2 pb-2">
                    {info.rooms.map((r) => (
                      <button key={r.url} type="button" disabled={busy} onClick={() => run("restage", { photo: r.url }, false)} className="cursor-pointer text-left text-[15px] hover:underline">
                        <img src={r.url} alt="" loading="lazy" className="mb-1 aspect-3/2 w-full rounded-lg object-cover" />{roomName(r.room)}
                      </button>
                    ))}
                  </div>
                ) : <p className="pb-2 text-soft">{info ? "This listing has no other empty room." : "Loading photos"}</p>)}
              </>
            )}
          </div>
          <div className="mt-auto flex flex-wrap items-center justify-between gap-2 pt-5 text-[15px] text-soft">
            <span>Hold B for the original. Scroll to zoom. U undoes an approval.</span>
            <button type="button" className="cursor-pointer font-semibold underline underline-offset-3" onClick={() => onDetails(lead.id)}>Lead details</button>
          </div>
        </>
      }>
      {lead.staged && lead.before && (
        <div className="relative h-full">
          <Viewer before={lead.before} after={lead.staged} room={roomName(lead.room)} holdBefore={hold} focus={focus} />
          {working && <div className="working pointer-events-none absolute inset-0 bg-night/55" />}
        </div>
      )}
    </FocusScreen>
  );
}
