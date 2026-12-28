import { Check, Copy, ExternalLink, FolderOpen, Mail, RefreshCw, Send } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { type Act, copy, getLead, type Lead, type LeadDetail, money, type State } from "./api";
import { FocusScreen, Key, step, useKeys } from "./Focus";
import { Button, cn, Select } from "./ui";

const FRESH_HOURS = 6;
const hoursOld = (iso: string | null) => (iso ? (Date.now() - Date.parse(`${iso}Z`)) / 36e5 : Infinity);
const ago = (hours: number) => (hours < 1 ? "just now" : hours < 48 ? `${Math.round(hours)} hours ago` : `${Math.round(hours / 24)} days ago`);

function Step({ done, title, note, children }: { done: boolean; title: string; note?: ReactNode; children: ReactNode }) {
  return (
    <li className="flex gap-3 border-b border-line py-4 last:border-0">
      <span className={cn("mt-0.5 grid size-6 shrink-0 place-items-center rounded-full border-2", done ? "border-pool bg-pool text-white" : "border-line")}>{done && <Check className="size-4" aria-label="Done" />}</span>
      <div className="min-w-0 flex-1"><p className="font-semibold">{title}</p>{note && <p className="text-[15px] text-soft">{note}</p>}<div className="mt-2 flex flex-wrap gap-2">{children}</div></div>
    </li>
  );
}

type QueueProps = { leads: Lead[]; version: number; act: Act; mail: State["mail"]; onClose: () => void; onDetails: (id: number) => void; onSender: () => void };
export function SendQueue({ leads, version, act, mail, onClose, onDetails, onSender }: QueueProps) {
  const ids = leads.map((l) => l.id);
  const [current, setCurrent] = useState<number | null>(null);
  const [detail, setDetail] = useState<LeadDetail | null>(null);
  const [picked, setPicked] = useState<"email" | "text" | null>(null);
  const [did, setDid] = useState({ copied: false, opened: false });
  const [checking, setChecking] = useState<number | null>(null);
  const [tried, setTried] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(0);
  const [edit, setEdit] = useState<string | null>(null);
  const [sure, setSure] = useState(false);
  const id = current !== null && ids.includes(current) ? current : ids[0] ?? null;
  const lead = leads.find((l) => l.id === id) ?? null;

  useEffect(() => { setDid({ copied: false, opened: false }); setPicked(null); setEdit(null); setSure(false); }, [id]);
  useEffect(() => {
    if (id === null) return;
    let mine = true;
    getLead(id).then((next) => mine && setDetail(next), () => mine && setDetail(null));
    return () => { mine = false; };
  }, [id, version]);

  const age = hoursOld(lead?.last_seen ?? null);
  const fresh = age < FRESH_HOURS;
  const recheck = async () => {
    if (id === null || checking !== null) return;
    setChecking(id);
    setTried((now) => [...now, id]);
    await act(`/api/leads/${id}/recheck`);
    setChecking(null);
  };
  // Opening a packet looks the listing up again, once, so nobody pitches a sold house.
  useEffect(() => { if (id !== null && !fresh && !tried.includes(id)) void recheck(); }, [id, fresh, checking]); // eslint-disable-line react-hooks/exhaustive-deps

  const info = detail?.id === id && detail?.packet ? detail : null;
  const packet = info?.packet;
  const channel = picked ?? packet?.channel ?? "email";
  const draft = packet?.drafts[channel] ?? "";
  const split = draft.startsWith("Subject: ");
  const subject = split ? draft.slice(9, draft.indexOf("\n")) : "";
  const body = edit ?? (split ? draft.slice(draft.indexOf("\n")).trim() : draft);
  const direct = !!mail.address && channel === "email" && !!lead?.email;
  const to = channel === "email" ? lead?.email : lead?.phone;
  const problems = lead?.checks.filter((c) => c.state === "fail") ?? [];
  const blockers = lead?.blockers.filter((b) => !b.startsWith("Recheck")) ?? [];
  const canSend = !!packet && !!to && !lead?.blockers.length && checking !== id && !busy;

  const go = (by: number) => setCurrent(step(ids, id, by));
  const copyBody = async () => { if (body) { await copy(body, "Message"); setDid((d) => ({ ...d, copied: true })); } };
  const openFolder = async () => { if (packet && await act(`/api/leads/${id}/open`)) setDid((d) => ({ ...d, opened: true })); };
  const logSent = async () => {
    if (!canSend || id === null) return;
    const next = step(ids, id, 1);
    setBusy(true);
    if (await act(`/api/leads/${id}/sent`, { channel })) { setSent(sent + 1); setCurrent(next); }
    setBusy(false);
  };
  const send = async (test: boolean) => {
    if (id === null || !packet || busy || (!test && !canSend)) return;
    if (!test && !sure) return setSure(true);
    const next = step(ids, id, 1);
    setBusy(true);
    if (await act(`/api/leads/${id}/send`, { subject, body, test }) && !test) { setSent(sent + 1); setCurrent(next); }
    setSure(false);
    setBusy(false);
  };
  useKeys({ c: () => void copyBody(), o: () => void openFolder(), s: () => void (direct ? send(false) : logSent()), ArrowRight: () => go(1), ArrowLeft: () => go(-1) });

  if (!lead) {
    return (
      <FocusScreen title="Send packets" note="" place="" canMove={false} onPrev={() => {}} onNext={() => {}} onClose={onClose}
        rail={<><p className="text-lg font-semibold">{sent ? "Follow-ups come due in three days." : "Approve a staged photo to build a packet."}</p><Button className="mt-4" onClick={onClose}>Back to the desk</Button></>}>
        <div className="grid h-full place-items-center p-6 text-center text-white"><p className="font-wide text-3xl font-bold">{sent ? `${sent} sent. The queue is empty.` : "No packets are waiting"}</p></div>
      </FocusScreen>
    );
  }
  return (
    <FocusScreen title={lead.address} note={`${lead.agent ?? "Agent unknown"}${lead.broker ? `, ${lead.broker}` : ""}. ${money(lead.price)}`}
      place={`${ids.indexOf(lead.id) + 1} of ${ids.length}${sent ? `, ${sent} sent` : ""}`} canMove={ids.length > 1} onPrev={() => go(-1)} onNext={() => go(1)} onClose={onClose}
      rail={
        <>
          {blockers.length > 0 && (
            <div className="mb-2 rounded-lg bg-lamp/45 px-4 py-3"><p className="font-semibold">This one can't go out yet</p><ul>{blockers.map((b) => <li key={b}>{b}</li>)}</ul>
              {blockers.some((b) => b.includes("mailing address")) && <Button size="sm" className="mt-2" onClick={onSender}>Add sender details</Button>}</div>
          )}
          {problems.length > 0 && (
            <div className="mb-2 rounded-lg bg-rust/10 px-4 py-3 text-rust"><p className="font-semibold">Look at the photo once more</p><p>{problems[0].note}</p>
              <Button size="sm" look="line" className="mt-2" onClick={() => act(`/api/leads/${id}/unapprove`)}>Move back to review</Button></div>
          )}
          <ol>
            <Step done={fresh && checking !== id} title={checking === id ? "Checking the listing" : fresh ? "Still for sale" : "Check the listing is still for sale"} note={checking === id ? "This takes a few seconds." : `Last confirmed ${ago(age)}.`}>
              <Button look="line" size="sm" asChild><a href={lead.url} target="_blank" rel="noreferrer">Open listing <ExternalLink /></a></Button>
              {!fresh && checking !== id && <><Button look="line" size="sm" disabled={checking !== null} onClick={recheck}><RefreshCw /> Check again</Button><Button look="line" size="sm" onClick={() => act(`/api/leads/${id}/active`)}>I saw it's active</Button></>}
            </Step>
            {direct ? (
              <Step done={false} title={`Email ${lead.agent ?? "the agent"}`} note={`To ${to}, from ${mail.address}, with before-after.jpg attached. ${mail.today} of ${mail.cap} sent in 24 hours.`}>
                <Button look="lamp" disabled={!canSend} onClick={() => send(false)}><Send /> {busy ? "Sending" : sure ? "Yes, send it now" : "Send email"} <Key>S</Key></Button>
                <Button look="line" size="sm" disabled={!packet || busy} onClick={() => send(true)}>Send me a test</Button>
                <Button look="quiet" size="sm" disabled={!canSend} onClick={logSent}>I already sent it</Button>
                {lead.phone && <Button look="quiet" size="sm" onClick={() => { setPicked("text"); setEdit(null); }}>Text instead</Button>}
              </Step>
            ) : <>
            {!mail.address && lead.email && <li className="border-b border-line py-4"><p className="font-semibold">Send from here</p><p className="mb-2 text-[15px] text-soft">Connect your mailbox and each packet goes out from this screen.</p><Button size="sm" onClick={onSender}><Mail /> Connect email</Button></li>}
            <Step done={did.copied} title="Copy the message" note={to ? `To ${to}` : `No ${channel === "email" ? "email" : "direct phone"} for this agent.`}>
              <Button size="sm" disabled={!body} onClick={copyBody}><Copy /> Copy message <Key>C</Key></Button>
              {to && <Button look="line" size="sm" onClick={() => copy(to, channel === "email" ? "Email address" : "Phone number")}>Copy {channel === "email" ? "address" : "number"}</Button>}
              {subject && <Button look="line" size="sm" onClick={() => copy(subject, "Subject")}>Copy subject</Button>}
              {channel === "email" && to && <Button look="line" size="sm" asChild><a href={`mailto:${to}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`} onClick={() => setDid((d) => ({ ...d, copied: true }))}><Mail /> Open in mail</a></Button>}
            </Step>
            <Step done={did.opened} title="Attach before-after.jpg" note="It's in the packet folder, labeled as virtually staged.">
              <Button size="sm" disabled={!packet} onClick={openFolder}><FolderOpen /> Open image folder <Key>O</Key></Button>
            </Step>
            <Step done={false} title="Send it yourself, then log it" note="Logging schedules the follow-up and opens the next packet.">
              {lead.email && lead.phone && <Select label="Sent by" hideLabel value={channel} onChange={(next) => { setPicked(next); setEdit(null); }} className="w-28" options={[{ value: "email", label: "Email" }, { value: "text", label: "Text" }]} />}
              <Button look="lamp" disabled={!canSend} onClick={logSent}>Log as sent <Key>S</Key></Button>
            </Step>
            </>}
          </ol>
          <div className="mt-auto flex justify-between pt-4 text-[15px] text-soft">
            <span>Arrow keys skip ahead.</span>
            <button type="button" className="cursor-pointer font-semibold underline underline-offset-3" onClick={() => onDetails(lead.id)}>Lead details</button>
          </div>
        </>
      }>
      <div className="h-full overflow-y-auto px-4 pb-6 sm:px-6">
        {packet?.before_after && <img src={packet.before_after} alt={`Labeled before and after of ${lead.address}`} className="mx-auto w-full max-w-[1100px] rounded-lg" />}
        <article className="mx-auto mt-4 max-w-[1100px] rounded-lg bg-card p-5 sm:p-6">
          {subject && <p className="mb-3 text-lg font-semibold">{subject}</p>}
          {packet ? <textarea aria-label="Message" rows={14} value={body} onChange={(e) => { setEdit(e.target.value); setSure(false); }} className="-m-2 field-sizing-content w-full max-w-[72ch] resize-none rounded-lg border border-line p-2" /> : <p>Building the packet</p>}
        </article>
      </div>
    </FocusScreen>
  );
}
