import { ChevronDown, ExternalLink, RotateCcw, Square } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { type Act, day, type Lead, money, STAGE_NAMES, type Stage, type State, usePipeline } from "./api";
import { ContactForm, LeadPanel } from "./LeadPanel";
import { ReviewDesk } from "./ReviewDesk";
import { SendQueue } from "./SendQueue";
import { Street } from "./Street";
import { Button, cn, Input, Menu, Panel, Tabs } from "./ui";

type View = "packets" | "review" | "follow" | "contact" | "talks" | "all";
const VIEW_OF: Partial<Record<Stage, View>> = { packet: "packets", review: "review", outreach: "follow", followup: "follow", contact: "contact", talks: "talks", won: "talks" };
const JOBS: { name: string; label: string }[] = [
  { name: "all", label: "Run everything" }, { name: "harvest", label: "Find new listings" }, { name: "contacts", label: "Find contacts" },
  { name: "recheck", label: "Recheck active listings" }, { name: "vision", label: "Check photos" }, { name: "stage", label: "Stage the next batch" },
];
const STEPS: Record<string, string> = { harvest: "Finding listings", contacts: "Finding contacts", vision: "Checking photos", stage: "Staging rooms" };

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function status(lead: Lead): string {
  if (lead.stage === "packet") return lead.blockers[0] ?? "Ready to send";
  if (lead.stage === "review") return lead.status === "rejected" ? "Rejected, needs a new render" : lead.checks.find((c) => c.state === "fail")?.note ?? (lead.checks.some((c) => c.state === "look" || c.state === "unsure") ? "Nothing failed, one thing to look at" : lead.checks.length ? "The house looks unchanged" : "Waiting for your review");
  if (lead.stage === "outreach") return lead.next_follow_at ? `Sent, follow up ${day(lead.next_follow_at)}` : "Sent";
  if (lead.stage === "followup") return lead.follow_due ? "Follow-up due" : lead.next_follow_at ? `Next follow-up ${day(lead.next_follow_at)}` : "Waiting on a reply";
  if (lead.stage === "contact") return "No email or direct phone";
  if (lead.stage === "filtered") return lead.exclude_reason ?? (lead.gone_at ? "Off the market" : lead.error) ?? "Filtered out";
  if (lead.stage === "stage") return lead.held ? `On hold: agent ${lead.held}` : "Ready to stage";
  return STAGE_NAMES[lead.stage];
}

function Rows({ leads, empty, onOpen }: { leads: Lead[]; empty: string; onOpen: (id: number) => void }) {
  if (!leads.length) return <p className="py-10 text-soft">{empty}</p>;
  return (
    <ul className="divide-y divide-line border-y border-line">
      {leads.map((lead) => (
        <li key={lead.id}>
          <button type="button" onClick={() => onOpen(lead.id)} className="grid w-full cursor-pointer grid-cols-[84px_1fr] items-center gap-x-4 gap-y-1 py-3 text-left hover:bg-white sm:grid-cols-[108px_1.3fr_1fr_1fr_auto] sm:pr-4">
            <span className="row-span-3 aspect-3/2 overflow-hidden rounded-md bg-line sm:row-span-1">{lead.thumb && <img src={lead.thumb} alt="" loading="lazy" className="size-full object-cover" />}</span>
            <span><span className="block font-semibold">{lead.address}</span><span className="text-[15px] text-soft">{money(lead.price)}, {lead.reasons.slice(0, 2).join(", ")}</span></span>
            <span className="text-[15px]"><span className="block">{lead.agent ?? "Agent unknown"}</span><span className="text-soft">{lead.broker}</span></span>
            <span className={cn("text-[15px] font-semibold", lead.follow_due && "text-rust")}>{status(lead)}</span>
            <span className="hidden font-wide text-xl font-bold tabular-nums sm:block" aria-label={`Score ${Math.round(lead.score ?? 0)}`}>{Math.round(lead.score ?? 0)}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function ReviewGrid({ leads, onOpen }: { leads: Lead[]; onOpen: (id: number) => void }) {
  if (!leads.length) return <p className="py-10 text-soft">No photos are waiting. Stage the next batch to get more.</p>;
  return (
    <ul className="grid gap-6 sm:grid-cols-2 xl:grid-cols-3">
      {leads.map((lead) => (
        <li key={lead.id}>
          <button type="button" onClick={() => onOpen(lead.id)} className="w-full cursor-pointer text-left">
            {lead.staged && <img src={lead.staged} alt="" loading="lazy" className="aspect-3/2 w-full rounded-lg object-cover" />}
            <span className="mt-2 block font-semibold">{lead.address}</span>
            <span className={cn("block text-[15px] text-soft", lead.checks.some((c) => c.state === "fail") && "text-rust")}>{status(lead)}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function ContactList({ leads, act, onOpen }: { leads: Lead[]; act: Act; onOpen: (id: number) => void }) {
  if (!leads.length) return <p className="py-10 text-soft">Every live lead has a contact.</p>;
  return (
    <ul className="grid gap-4 xl:grid-cols-2">
      {leads.map((lead) => (
        <li key={lead.id} className="rounded-xl bg-card p-5">
          <div className="mb-4 flex items-start gap-4">
            {lead.thumb && <img src={lead.thumb} alt="" loading="lazy" className="aspect-3/2 w-28 rounded-md object-cover" />}
            <div className="flex-1">
              <h3 className="text-lg">{lead.address}</h3>
              <p className="text-[15px] text-soft">{lead.office_phone ? `Office line ${lead.office_phone}. Ask for the agent's email.` : "Not found by MLS number. Check the listing."}</p>
              <div className="mt-1 flex gap-4 text-[15px] font-semibold">
                <a href={lead.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 underline underline-offset-3">Open listing <ExternalLink className="size-4" /></a>
                <button type="button" className="cursor-pointer underline underline-offset-3" onClick={() => onOpen(lead.id)}>Details</button>
              </div>
            </div>
          </div>
          <ContactForm lead={lead} act={act} />
        </li>
      ))}
    </ul>
  );
}

/** The one thing worth doing next. */
function nextStep(state: State, count: (view: View) => number): { text: string; label: string; go: View | "sender" | "all-jobs" | "send" | "desk" } {
  const packets = state.leads.filter((l) => l.stage === "packet");
  const due = state.leads.filter((l) => l.follow_due).length;
  const renders = state.leads.filter((l) => l.stage === "review" && l.status === "staged").length;
  const ready = packets.filter((l) => l.blockers.every((b) => b.startsWith("Recheck"))).length;
  if (packets.length && !(state.sender.name && state.sender.address))
    return { text: `${plural(packets.length, "packet")} can go out once you add your name and mailing address.`, label: "Add sender details", go: "sender" };
  if (due) return { text: `${plural(due, "follow-up is", "follow-ups are")} due.`, label: "See follow-ups", go: "follow" };
  if (ready) return { text: `${plural(ready, "packet is", "packets are")} ready to send.`, label: "Start sending", go: "send" };
  if (renders) return { text: `${plural(renders, "staged photo needs", "staged photos need")} your review.`, label: "Start reviewing", go: "desk" };
  if (count("contact")) return { text: `${plural(count("contact"), "lead needs", "leads need")} an agent contact.`, label: "Add contacts", go: "contact" };
  return { text: "Nothing is waiting on you. Run the pipeline to find new listings.", label: "Run everything", go: "all-jobs" };
}

function MailForm({ mail, act }: { mail: State["mail"]; act: Act }) {
  const [form, setForm] = useState({ address: "", password: "", host: "smtp.gmail.com" });
  const [busy, setBusy] = useState(false);
  const bind = (key: keyof typeof form) => ({ value: form[key], onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }) });
  return (
    <section className="mt-7 border-t border-line pt-5">
      <h3 className="mb-2 text-lg">Send from your mailbox</h3>
      {mail.address ? (
        <><p>Connected as {mail.address}. {mail.today} of {mail.cap} emails sent in the last 24 hours.</p><Button look="line" className="mt-3" onClick={() => act("/api/mail/off")}>Disconnect</Button></>
      ) : (
        <form className="grid gap-4" onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          if (await act("/api/mail", form)) setForm({ ...form, password: "" });
          setBusy(false);
        }}>
          <p>For Gmail, turn on 2-Step Verification, then <a className="font-semibold underline underline-offset-3" href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">create an app password</a> and paste it here. It is saved only on this computer.</p>
          <Input label="Email address" type="email" autoComplete="email" required {...bind("address")} />
          <Input label="App password" type="password" autoComplete="off" required {...bind("password")} />
          <Input label="Mail server" autoComplete="off" hint="Leave this for Gmail and Google Workspace" {...bind("host")} />
          <Button type="submit" className="justify-self-start" disabled={busy}>{busy ? "Checking the login" : "Connect email"}</Button>
        </form>
      )}
    </section>
  );
}

function SenderPanel({ state, act, onClose }: { state: State; act: Act; onClose: () => void }) {
  const [name, setName] = useState(state.sender.name);
  const [address, setAddress] = useState(state.sender.address);
  return (
    <Panel open onClose={onClose} title="Sender and email">
      <form className="grid gap-4" onSubmit={async (e) => { e.preventDefault(); if (await act("/api/sender", { name, address })) onClose(); }}>
        <p>These go at the end of every message. US law requires a mailing address on commercial email; a PO box is fine.</p>
        <Input label="Your name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
        <Input label="Mailing address" autoComplete="street-address" value={address} onChange={(e) => setAddress(e.target.value)} />
        <Button type="submit" className="justify-self-start">Save sender</Button>
      </form>
      <MailForm mail={state.mail} act={act} />
    </Panel>
  );
}

type Desk = { kind: "review" | "send"; id: number | null } | null;
const readDesk = (): Desk => (location.hash === "#review" ? { kind: "review", id: null } : location.hash === "#send" ? { kind: "send", id: null } : null);
function readHash(): number | null {
  const match = /^#lead-(\d+)$/.exec(location.hash);
  return match ? Number(match[1]) : null;
}

export function App() {
  const { state, offline, version, act } = usePipeline();
  const [view, setView] = useState<View>("packets");
  const [stage, setStage] = useState<Stage | null>(null);
  const [open, setOpen] = useState<number | null>(readHash);
  const [desk, setDesk] = useState<Desk>(readDesk);
  const [sender, setSender] = useState(false);
  const [log, setLog] = useState(false);
  const [run, setRun] = useState(0);
  const [search, setSearch] = useState("");

  useEffect(() => {
    const sync = () => { setOpen(readHash()); setDesk(readDesk()); };
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, []);
  const show = (id: number | null) => {
    history.replaceState(null, "", id ? `#lead-${id}` : location.pathname);
    setOpen(id);
  };

  const work = (next: Desk) => {
    history.replaceState(null, "", next ? `#${next.kind}` : location.pathname);
    setOpen(null);
    setDesk(next);
  };

  const leads = state?.leads;
  const lists = useMemo(() => {
    const pick = (...stages: Stage[]) => (leads ?? []).filter((l) => stages.includes(l.stage));
    const words = search.trim().toLowerCase();
    return {
      packets: pick("packet"), review: pick("review"), contact: pick("contact"), talks: pick("talks", "won"),
      follow: pick("outreach", "followup").sort((a, b) => (a.next_follow_at ?? "9").localeCompare(b.next_follow_at ?? "9")),
      all: (leads ?? []).filter((l) => (!stage || l.stage === stage) && (!words || `${l.address} ${l.agent} ${l.broker}`.toLowerCase().includes(words))),
    } satisfies Record<View, Lead[]>;
  }, [leads, stage, search]);

  if (!state) {
    return <main className="grid min-h-dvh place-items-center p-6 text-center">{offline ? "The local server is not running. Start it with ./app.sh" : "Opening the pipeline"}</main>;
  }

  const { job, report, spend } = state;
  const next = nextStep(state, (v) => lists[v].length);
  const start = (name: string) => { setLog(true); void act("/api/jobs", { name }); };
  const go = (target: typeof next.go) => {
    if (target === "sender") setSender(true);
    else if (target === "all-jobs") start("all");
    else if (target === "send") work({ kind: "send", id: null });
    else if (target === "desk") work({ kind: "review", id: null });
    else { setView(target); document.getElementById("work")?.scrollIntoView({ behavior: "smooth" }); }
  };
  const select = (picked: Stage | null) => {
    setStage(picked);
    if (picked) setView(VIEW_OF[picked] ?? "all");
  };

  return (
    <>
      <header className="night bg-night text-white">
        <div className="mx-auto max-w-[1440px] px-4 pt-4 pb-6 sm:px-8">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="mr-auto text-xl">Staging desk</h1>
            <Button look="night" onClick={() => setSender(true)}>{state.sender.name || "Add sender"}</Button>
            {job.running
              ? <Button look="night" onClick={() => act("/api/jobs/stop")}><Square /> Stop run</Button>
              : <Menu trigger={<Button look="lamp">Run <ChevronDown /></Button>} items={JOBS.map((j) => ({ label: j.label, onSelect: () => start(j.name) }))} />}
          </div>

          <div className="mt-7 mb-6 flex flex-wrap items-center gap-x-6 gap-y-3">
            <h2 className="max-w-[26ch] flex-1 basis-80 text-3xl sm:text-4xl">{next.text}</h2>
            <Button look="lamp" className="min-h-12 px-5 text-base" disabled={job.running && next.go === "all-jobs"} onClick={() => go(next.go)}>{next.label}</Button>
          </div>

          <Street leads={state.leads} step={job.step} selected={stage} run={run} onSelect={select} onOpen={show} />

          <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-2 text-[15px] text-white/85">
            <span>{report.sent} sent</span><span>{report.replied} replied</span><span>{report.won} won</span>
            <span>${report.revenue.toLocaleString()} agreed</span>
            <span>${spend.day.toFixed(2)} of ${spend.cap} model spend today</span>
            <span className="flex-1" />
            {(job.running || job.finished > 0) && (
              <Button look="night" size="sm" aria-expanded={log} onClick={() => setLog(!log)}>
                {job.running ? STEPS[job.step ?? ""] ?? "Working" : job.cancelled ? "Run stopped" : job.ok ? "Run finished" : "Run failed"}
              </Button>
            )}
            <Button look="night" size="sm" onClick={() => setRun(run + 1)}><RotateCcw /> Replay</Button>
          </div>
          {log && (job.running || job.finished > 0) && (
            <pre className="mt-3 max-h-56 overflow-auto bg-black/35 p-4 text-sm whitespace-pre-wrap" tabIndex={0} aria-label="Run output">{job.lines.slice(-24).join("\n") || "Starting"}</pre>
          )}
        </div>
      </header>

      {offline && <p role="alert" className="bg-rust px-4 py-3 text-center text-white">Lost the local server. Start it again with ./app.sh</p>}

      <main id="work" className="mx-auto max-w-[1440px] px-4 py-8 sm:px-8">
        <Tabs<View> label="Work" value={view} onChange={(v) => { setView(v); setStage(null); }} tabs={[
          { value: "packets", label: "Packets", count: lists.packets.length }, { value: "review", label: "Review", count: lists.review.length },
          { value: "follow", label: "Follow-ups", count: lists.follow.length }, { value: "contact", label: "Needs contact", count: lists.contact.length },
          { value: "talks", label: "In talks and won", count: lists.talks.length }, { value: "all", label: "All leads", count: state.leads.length },
        ]}>
          {view === "packets" && (
            <>
              {lists.packets.length > 0 && <Button className="mb-4" onClick={() => work({ kind: "send", id: null })}>Send packets one by one</Button>}
              <Rows leads={lists.packets} onOpen={show} empty="No packets yet. Approve a staged photo to build one." />
            </>
          )}
          {view === "review" && <ReviewGrid leads={lists.review} onOpen={(id) => work({ kind: "review", id })} />}
          {view === "follow" && <Rows leads={lists.follow} onOpen={show} empty="Nothing sent yet. Follow-ups appear here three days after you log a send." />}
          {view === "contact" && <ContactList leads={lists.contact} act={act} onOpen={show} />}
          {view === "talks" && <Rows leads={lists.talks} onOpen={show} empty="No replies yet. Log one from a lead you have sent." />}
          {view === "all" && (
            <>
              <div className="mb-4 flex flex-wrap items-end gap-3">
                <Input label="Search address or agent" type="search" value={search} onChange={(e) => setSearch(e.target.value)} className="w-full max-w-sm" />
                {stage && <Button look="line" className="h-11" onClick={() => setStage(null)}>Showing {STAGE_NAMES[stage].toLowerCase()}. Show all</Button>}
              </div>
              <Rows leads={lists.all} onOpen={show} empty="No leads match." />
            </>
          )}
        </Tabs>
      </main>

      {desk?.kind === "review" && <ReviewDesk leads={state.leads} rendering={state.rendering} start={desk.id} version={version} act={act} onClose={() => work(null)} onDetails={show} />}
      {desk?.kind === "send" && <SendQueue leads={lists.packets} mail={state.mail} version={version} act={act} smtp={state.smtp} jobRunning={job.running} onClose={() => work(null)} onDetails={show} onSender={() => setSender(true)} />}
      {open !== null && <LeadPanel mail={state.mail} id={open} version={version} act={act} offer={state.offer} smtp={state.smtp} jobRunning={job.running} onReview={(id) => work({ kind: "review", id })} onClose={() => show(null)} onOpen={show} />}
      {sender && <SenderPanel state={state} act={act} onClose={() => setSender(false)} />}
    </>
  );
}
