import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";

export const STAGES = ["harvest", "contact", "vision", "stage", "review", "packet", "outreach", "followup", "talks", "won"] as const;
export type Stage = (typeof STAGES)[number] | "lost" | "filtered";

export const STAGE_NAMES: Record<Stage, string> = {
  harvest: "Harvest", contact: "Contact", vision: "Photo check", stage: "Staging", review: "Review", packet: "Packet",
  outreach: "Outreach", followup: "Follow-up", talks: "In talks", won: "Won", lost: "Lost", filtered: "Filtered out",
};

export type Check = { key: string; label: string; state: "pass" | "fail" | "look" | "unsure" | "none"; note: string; box?: number[] | null };
export type Lead = {
  id: number; address: string; city: string | null; state: string | null; zip: string | null; price: number | null;
  dom: number | null; score: number | null; status: string; stage: Stage; room: string | null;
  agent: string | null; broker: string | null; email: string | null; phone: string | null; office_phone: string | null;
  contact_ok: number; contact_source: string | null; url: string; new_construction: number | null; qc_flag: string | null;
  sent_at: string | null; followups: number | null; next_follow_at: string | null; reply_kind: string | null;
  error: string | null; exclude_reason: string | null; gone_at: string | null; reject_reason: string | null;
  beds: number | null; baths: number | null; sqft: number | null; year_built: number | null;
  thumb: string | null; staged: string | null; before: string | null; reasons: string[]; blockers: string[];
  follow_due: boolean; held: string | null; checks: Check[]; look: string | null; last_seen: string | null; proof_ok_at: string | null;
};

export type Extra = { id: number; room: string | null; status: string; qc_flag: string | null; before: string | null; staged: string | null; photo_url: string };
export type LeadDetail = Lead & {
  remarks: string | null; mls_id: string | null; notes: string | null; contact_url: string | null; stage_photo: string | null;
  vision_cost: number | null; stage_cost: number | null; photos: string[]; empty: number[]; extras: Extra[];
  events: { at: string; kind: string; channel: string | null; detail: string | null }[];
  rooms: { n: number | null; url: string; room: string }[];
  looks: { id: string; name: string; about: string; current: boolean }[];
  others: { id: number; address: string; score: number }[];
  order: { images: number | null; amount: number | null; folder: string | null; delivered_at: string | null; files?: string[]; message?: string } | null;
  packet: { folder: string; drafts: Record<"email" | "text" | "follow_up", string>; channel: "email" | "text"; before_after: string | null; after: string | null } | null;
};

export type State = {
  leads: Lead[]; sender: { name: string; address: string };
  job: { name: string | null; step: string | null; running: boolean; ok: boolean | null; cancelled: boolean; finished: number; lines: string[] };
  report: { sent: number; replied: number; positive: number; won: number; revenue: number; cost: number };
  offer: { image: number; package: number; images: number };
  mail: { address: string | null; today: number; cap: number };
  rendering: number[];
  spend: { day: number; cap: number; budget: number };
  smtp: boolean;
};

async function call<T>(path: string, body?: object): Promise<T> {
  const response = await fetch(path, body && {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({ error: "The server sent an unreadable answer." }));
  if (!response.ok) throw new Error(data.error ?? "That did not work.");
  return data as T;
}

export const getLead = (id: number) => call<LeadDetail>(`/api/leads/${id}`);

/** Live pipeline state. Polls faster while a run is going. */
export function usePipeline() {
  const [state, setState] = useState<State | null>(null);
  const [offline, setOffline] = useState(false);
  const [version, setVersion] = useState(0);
  const last = useRef("");

  const refresh = useCallback(async () => {
    try {
      const next = await call<State>("/api/state");
      const text = JSON.stringify(next);
      if (text !== last.current) {
        last.current = text;
        setState(next);
        setVersion((v) => v + 1);
      }
      setOffline(false);
    } catch {
      setOffline(true);
    }
  }, []);

  const running = state?.job.running ?? false;
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => document.hidden || void refresh(), running ? 1500 : 5000);
    return () => clearInterval(timer);
  }, [refresh, running]);

  /** Run one action, report the outcome, and reload. Returns whether it worked. */
  const act = useCallback(async (path: string, body: object = {}, undo?: () => void) => {
    try {
      const { message } = await call<{ message: string }>(path, body);
      toast.success(message, undo && { action: { label: "Undo", onClick: undo }, duration: 7000 });
      await refresh();
      return true;
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "That did not work.");
      return false;
    }
  }, [refresh]);

  return { state, offline, version, act };
}
export type Act = ReturnType<typeof usePipeline>["act"];

export const money = (value: number | null) => (value ? `$${value.toLocaleString("en-US")}` : "Price unknown");
export const day = (iso: string | null) =>
  iso ? new Date(`${iso}Z`).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
export async function copy(text: string, what: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast.success(`${what} copied.`);
  } catch {
    toast.error("The browser blocked copying. Select the text instead.");
  }
}
