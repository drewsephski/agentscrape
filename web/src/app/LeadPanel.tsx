import { Copy, ExternalLink, FolderOpen, Mail, MoreHorizontal } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { type Act, copy, day, getLead, type LeadDetail, money, STAGE_NAMES } from "./api";
import { Compare } from "./Compare";
import { Button, cn, Input, Menu, Panel, Select, Tabs } from "./ui";

const ROOMS: Record<string, string> = { living: "Living room", dining: "Dining room", bedroom: "Bedroom", office: "Office" };
export const roomName = (room: string | null) => ROOMS[room ?? ""] ?? "Room";

export type RejectReason = "scale" | "structure" | "style" | "photo" | "other";
export const REJECTS: { value: RejectReason; label: string }[] = [
  { value: "structure", label: "It changed or blocks part of the house" },
  { value: "scale", label: "Furniture is the wrong size" },
  { value: "style", label: "Style doesn't suit the home" },
  { value: "photo", label: "Wrong photo, try another room" },
  { value: "other", label: "Something else" },
];

function Section({ title, children }: { title: string; children: ReactNode }) {
  return <section className="mt-8 first:mt-0"><h3 className="mb-3 text-lg">{title}</h3>{children}</section>;
}

export function ReviewActions({ id, act, onDone }: { id: number; act: Act; onDone?: () => void }) {
  const [reason, setReason] = useState<RejectReason>("structure");
  const [busy, setBusy] = useState(false);
  const run = async (action: string, body?: object) => {
    setBusy(true);
    if (await act(`/api/leads/${id}/${action}`, body)) onDone?.();
    setBusy(false);
  };
  return (
    <div className="flex flex-wrap items-end gap-2">
      <Button look="lamp" disabled={busy} onClick={() => run("approve")}>Approve</Button>
      <Select label="Problem" hideLabel value={reason} onChange={setReason} options={REJECTS} className="min-w-64 flex-1" />
      <Button look="line" disabled={busy} onClick={() => run("restage", { reason })}>Reject and render again</Button>
    </div>
  );
}

export function ContactForm({ lead, act, onDone }: { lead: Pick<LeadDetail, "id" | "agent" | "broker" | "email" | "phone">; act: Act; onDone?: () => void }) {
  const [form, setForm] = useState({ agent: lead.agent ?? "", broker: lead.broker ?? "", email: lead.email ?? "", phone: lead.phone ?? "" });
  const [busy, setBusy] = useState(false);
  const bind = (key: keyof typeof form) => ({ value: form[key], onChange: (e: { target: { value: string } }) => setForm({ ...form, [key]: e.target.value }) });
  return (
    <form className="grid gap-3 sm:grid-cols-2" onSubmit={async (event) => {
      event.preventDefault();
      setBusy(true);
      if (await act(`/api/leads/${lead.id}/contact`, form)) onDone?.();
      setBusy(false);
    }}>
      <Input label="Agent" autoComplete="off" {...bind("agent")} />
      <Input label="Brokerage" autoComplete="off" {...bind("broker")} />
      <Input label="Email" type="email" autoComplete="off" {...bind("email")} />
      <Input label="Direct phone" type="tel" autoComplete="off" hint="Not the office line" {...bind("phone")} />
      <Button type="submit" disabled={busy} className="justify-self-start">Save contact</Button>
    </form>
  );
}

function Packet({ lead, act }: { lead: LeadDetail; act: Act }) {
  const packet = lead.packet!;
  type Draft = keyof typeof packet.drafts;
  const following = lead.stage === "outreach" || lead.stage === "followup";
  const [draft, setDraft] = useState<Draft>(following ? "follow_up" : packet.channel);
  const [channel, setChannel] = useState<"email" | "text">(packet.channel);
  const text = packet.drafts[draft];
  const [subject, body] = text.startsWith("Subject: ") ? [text.slice(9, text.indexOf("\n")), text.slice(text.indexOf("\n")).trim()] : ["", text];
  const mail = `mailto:${lead.email}?subject=${encodeURIComponent(subject || `Re: ${lead.address}`)}&body=${encodeURIComponent(body)}`;
  return (
    <Section title={following ? "Follow up" : "Packet"}>
      {lead.stage === "packet" && lead.blockers.length > 0 && (
        <ul className="mb-4 rounded-lg bg-lamp/45 px-4 py-3">{lead.blockers.map((b) => <li key={b}>{b}</li>)}</ul>
      )}
      {packet.before_after && <img src={packet.before_after} alt={`Labeled before and after of ${lead.address}`} className="mb-4 w-full rounded-lg" />}
      <Tabs<Draft> label="Message" value={draft} onChange={setDraft} tabs={[{ value: "email", label: "Email" }, { value: "text", label: "Text" }, { value: "follow_up", label: "Follow-up" }]}>
        <div className="rounded-lg border border-line p-4">
          {subject && <p className="mb-3 font-semibold">{subject}</p>}
          <p className="max-w-[68ch] whitespace-pre-wrap">{body}</p>
        </div>
      </Tabs>
      <div className="mt-3 flex flex-wrap gap-2">
        {subject && <Button look="line" onClick={() => copy(subject, "Subject")}><Copy /> Copy subject</Button>}
        <Button look="line" onClick={() => copy(body, "Message")}><Copy /> Copy message</Button>
        {lead.email && draft !== "text" && <Button look="line" asChild><a href={mail}><Mail /> Open in mail</a></Button>}
        <Button look="line" onClick={() => act(`/api/leads/${lead.id}/open`)}><FolderOpen /> Open image folder</Button>
      </div>
      <p className="mt-3 text-[15px] text-soft">Attach before-after.jpg from the folder, send it yourself, then log it here.</p>
      {(lead.stage === "packet" || following) && (
        <div className="mt-4 flex flex-wrap items-end gap-2">
          <Select label="Sent by" value={channel} onChange={setChannel} className="w-36" options={[{ value: "email", label: "Email" }, { value: "text", label: "Text" }]} />
          {lead.stage === "packet"
            ? <Button look="lamp" disabled={lead.blockers.length > 0} onClick={() => act(`/api/leads/${lead.id}/sent`, { channel })}>Log as sent</Button>
            : <Button look="lamp" disabled={(lead.followups ?? 0) >= 2} onClick={() => act(`/api/leads/${lead.id}/follow`, { channel })}>Log follow-up</Button>}
        </div>
      )}
    </Section>
  );
}

function Reply({ lead, act }: { lead: LeadDetail; act: Act }) {
  const [kind, setKind] = useState("interested");
  return (
    <Section title="They replied">
      <div className="flex flex-wrap items-end gap-2">
        <Select label="What they said" value={kind} onChange={setKind} className="w-64" options={[
          { value: "interested", label: "Interested" }, { value: "question", label: "Asked a question" },
          { value: "price", label: "Asked about price" }, { value: "no", label: "No thanks" }, { value: "auto", label: "Automatic reply" },
        ]} />
        <Button onClick={() => act(`/api/leads/${lead.id}/reply`, { kind })}>Log reply</Button>
      </div>
    </Section>
  );
}

function Delivery({ lead, act, offer }: { lead: LeadDetail; act: Act; offer: { image: number; package: number; images: number } }) {
  const kept = lead.extras.filter((e) => e.status === "approved").length;
  const suggested = kept ? offer.package : offer.image;
  const [amount, setAmount] = useState(String(lead.order?.amount ?? suggested));
  const [picked, setPicked] = useState<number[]>([]);
  const path = `/api/leads/${lead.id}`;
  const toggle = (n: number) => setPicked((now) => (now.includes(n) ? now.filter((x) => x !== n) : [...now, n]));
  return (
    <>
      <Section title="Stage more rooms">
        <p className="mb-3 text-[15px] text-soft">Pick empty rooms from this listing. Each one costs about 6 cents to render.</p>
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
          {lead.photos.map((url, i) => lead.empty.includes(i + 1) && url !== lead.stage_photo && (
            <button key={url} type="button" aria-pressed={picked.includes(i + 1)} aria-label={`Photo ${i + 1}`} onClick={() => toggle(i + 1)}
              className={cn("aspect-3/2 cursor-pointer overflow-hidden rounded-lg border-3", picked.includes(i + 1) ? "border-pool" : "border-transparent")}>
              <img src={url} alt="" loading="lazy" className="size-full object-cover" />
            </button>
          ))}
        </div>
        <Button className="mt-3" look="line" disabled={!picked.length} onClick={async () => { if (await act(`${path}/extra`, { photos: picked })) setPicked([]); }}>
          {picked.length ? `Stage ${picked.length} more` : "Stage more"}
        </Button>
        {lead.extras.map((extra) => extra.staged && extra.before && (
          <div key={extra.id} className="mt-4">
            <Compare before={extra.before} after={extra.staged} room={roomName(extra.room)} />
            {extra.qc_flag && <p className="mt-2 text-rust">Check: {extra.qc_flag}</p>}
            <div className="mt-2 flex gap-2">
              {extra.status !== "approved" && <Button size="sm" onClick={() => act(`${path}/keep-extra`, { extra: extra.id })}>Add to delivery</Button>}
              <Button size="sm" look="line" onClick={() => act(`${path}/remove-extra`, { extra: extra.id })}>Remove</Button>
            </div>
          </div>
        ))}
      </Section>
      <Section title="Deliver and record the sale">
        <div className="flex flex-wrap items-end gap-2">
          <Button onClick={() => act(`${path}/deliver`)}>Prepare full-size files</Button>
          {lead.order?.folder && <Button look="line" onClick={() => act(`${path}/open`, { order: true })}><FolderOpen /> Open files</Button>}
          {lead.order?.message && <Button look="line" onClick={() => copy(lead.order!.message!, "Delivery note")}><Copy /> Copy delivery note</Button>}
          {lead.order?.folder && !lead.order.delivered_at && <Button look="line" onClick={() => act(`${path}/delivered`)}>Log as delivered</Button>}
        </div>
        {lead.order?.delivered_at && <p className="mt-3">Delivered {day(lead.order.delivered_at)}.</p>}
        <form className="mt-4 flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void act(`${path}/won`, { amount }); }}>
          <Input label="Agreed amount ($)" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} className="w-44" />
          <Button type="submit" look="lamp">{lead.stage === "won" ? "Update amount" : "Record sale"}</Button>
        </form>
      </Section>
    </>
  );
}

const EVENTS: Record<string, string> = { sent: "Sent", follow: "Followed up", reply: "Replied", won: "Won", dead: "Marked lost", delivered: "Delivered" };

type LeadPanelProps = { id: number; version: number; act: Act; offer: { image: number; package: number; images: number }; onClose: () => void; onOpen: (id: number) => void };
export function LeadPanel({ id, version, act, offer, onClose, onOpen }: LeadPanelProps) {
  const [lead, setLead] = useState<LeadDetail | null>(null);
  const [failed, setFailed] = useState("");
  const [note, setNote] = useState("");
  useEffect(() => {
    let current = true;
    getLead(id).then((next) => { if (current) { setLead(next); setFailed(""); } }, (error: Error) => { if (current) setFailed(error.message); });
    return () => { current = false; };
  }, [id, version]);

  if (!lead || lead.id !== id) return <Panel open side onClose={onClose} title={failed ? "Could not open this lead" : "Opening lead"}>{failed}</Panel>;

  const path = `/api/leads/${id}`;
  const facts = [lead.beds && `${lead.beds} bed`, lead.baths && `${lead.baths} bath`, lead.sqft && `${lead.sqft.toLocaleString()} sq ft`, lead.year_built && `built ${lead.year_built}`].filter(Boolean).join(", ");
  const sent = lead.stage === "outreach" || lead.stage === "followup";
  const why = lead.exclude_reason ?? (lead.gone_at ? "No longer active on the market" : lead.error);
  const editable = !["lost", "filtered"].includes(lead.stage);

  return (
    <Panel open side onClose={onClose} title={lead.address} note={<>{lead.city}, {lead.state} {lead.zip}. {money(lead.price)}. {facts}.</>}>
      <div className="mb-5 flex flex-wrap items-center gap-2">
        <span className="rounded-md bg-ink px-3 py-1.5 font-semibold text-white">{STAGE_NAMES[lead.stage]}</span>
        <span className="font-semibold">Score {Math.round(lead.score ?? 0)}</span>
        <span className="flex-1" />
        <Button look="line" size="sm" asChild><a href={lead.url} target="_blank" rel="noreferrer">Listing <ExternalLink /></a></Button>
        <Menu trigger={<Button look="line" size="sm" aria-label="More actions"><MoreHorizontal /></Button>} items={[
          { label: "Move back to review", onSelect: () => act(`${path}/unapprove`), disabled: lead.status !== "approved" },
          { label: "Mark as lost", danger: true, onSelect: () => act(`${path}/dead`), disabled: !lead.sent_at || lead.stage === "won" || lead.stage === "lost" },
          { label: "Drop this lead", danger: true, onSelect: () => act(`${path}/drop`), disabled: !!lead.sent_at || lead.stage === "filtered" },
        ]} />
      </div>
      {lead.stage === "filtered" && why && <p className="mb-5 rounded-lg bg-page px-4 py-3">Filtered out: {why}.</p>}
      {lead.held && <p className="mb-5 rounded-lg bg-page px-4 py-3">On hold. This agent {lead.held}.</p>}

      {lead.staged && lead.before
        ? <Compare before={lead.before} after={lead.staged} room={roomName(lead.room)} />
        : lead.thumb && <img src={lead.thumb} alt={`${roomName(lead.room)} at ${lead.address}`} className="w-full rounded-xl" />}

      {lead.stage === "review" && (
        <div className="mt-4">
          {lead.qc_flag && <p className="mb-3 rounded-lg bg-rust/10 px-4 py-3 text-rust">Automatic check found: {lead.qc_flag}</p>}
          {lead.status === "staged" ? <ReviewActions id={id} act={act} /> : (
            <div className="flex flex-wrap items-center gap-3">
              <p className="flex-1">Rejected: {REJECTS.find((r) => r.value === lead.reject_reason)?.label.toLowerCase()}.</p>
              <Button look="lamp" onClick={() => act(`${path}/restage`)}>Render again</Button>
            </div>
          )}
        </div>
      )}

      <div className="mt-8">
        {lead.packet && (lead.stage === "packet" || sent) && <Packet key={lead.stage} lead={lead} act={act} />}
        {sent && <Reply lead={lead} act={act} />}
        {(lead.stage === "talks" || lead.stage === "won") && <Delivery key={lead.stage} lead={lead} act={act} offer={offer} />}

        <Section title="Why this one">
          <ul className="list-disc pl-5">{lead.reasons.map((r) => <li key={r}>{r[0].toUpperCase() + r.slice(1)}</li>)}</ul>
          {lead.others.length > 0 && (
            <p className="mt-3">Same agent: {lead.others.map((o, i) => (
              <span key={o.id}>{i > 0 && ", "}<button type="button" className="cursor-pointer font-semibold underline underline-offset-3" onClick={() => onOpen(o.id)}>{o.address}</button></span>
            ))}</p>
          )}
        </Section>

        <Section title="Agent contact">
          {lead.contact_ok
            ? <p className="mb-3">{lead.contact_source === "manual" ? "Confirmed by you." : "Matched to this listing by MLS number."} {lead.contact_url && <a className="underline underline-offset-3" href={lead.contact_url} target="_blank" rel="noreferrer">See the source</a>}</p>
            : <p className="mb-3">No email or direct phone yet.{lead.office_phone && ` The office line is ${lead.office_phone}; call it and ask for the agent's email.`} MLS number {lead.mls_id}.</p>}
          {editable && <ContactForm key={`${lead.email}${lead.phone}${lead.agent}`} lead={lead} act={act} />}
        </Section>

        <Section title="Listing photos">
          <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
            {lead.photos.slice(0, 40).map((url, i) => (
              <a key={url} href={url} target="_blank" rel="noreferrer" aria-label={`Open photo ${i + 1}`} className="aspect-3/2 overflow-hidden rounded-lg bg-page">
                <img src={url} alt="" loading="lazy" className="size-full object-cover" />
              </a>
            ))}
          </div>
        </Section>

        <Section title="Notes and history">
          <form className="flex items-end gap-2" onSubmit={async (e) => { e.preventDefault(); if (await act(`${path}/note`, { text: note })) setNote(""); }}>
            <Input label="Add a note" value={note} onChange={(e) => setNote(e.target.value)} className="flex-1" />
            <Button type="submit" look="line" disabled={!note.trim()} className="h-11">Save note</Button>
          </form>
          {lead.notes && <p className="mt-3 whitespace-pre-wrap">{lead.notes}</p>}
          <ul className="mt-3 text-[15px] text-soft">
            {lead.events.map((e) => <li key={e.at + e.kind}>{day(e.at)}: {EVENTS[e.kind] ?? e.kind}{e.channel && ` by ${e.channel}`}{e.detail && ` (${e.detail})`}</li>)}
          </ul>
        </Section>
      </div>
    </Panel>
  );
}
