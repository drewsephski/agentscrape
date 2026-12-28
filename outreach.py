#!/usr/bin/env python3
"""outreach.py - contacts, sendable packets, send log, follow-ups, report.

Nothing here sends a message or takes a payment. You send it, then log it.

  python outreach.py sender --name "Jo Lee" --address "PO Box 1, Town, ST 00000"
  python outreach.py lookup               # strong leads that need a contact
  python outreach.py contact 12 --agent "Jo Lee" --email jo@x.com --phone 479-555-0100
  python outreach.py next                 # packets ready to send
  python outreach.py next --open          # also open each packet folder
  python outreach.py log 12               # mark sent now (--channel email|text)
  python outreach.py due                  # follow-ups due today
  python outreach.py follow 12            # log a follow-up, schedule the next
  python outreach.py reply 12 --kind interested
  python outreach.py deliver 12           # full-size labeled files after a yes
  python outreach.py sold 12 --amount 99
  python outreach.py dead 12
  python outreach.py note 12 "asked for samples"
  python outreach.py report
  python outreach.py status
  python outreach.py export backup.csv
"""
import argparse, csv, sqlite3, subprocess, sys

import actions
import db
import packet
import targeting
from actions import LIVE


def money(value):
    return f"${value:,}" if value else "price unknown"


def cmd_sender(c, a):
    print(actions.save_sender(c, a.name, a.address))


def cmd_lookup(c, a):
    rows = c.execute(f"""SELECT * FROM targets WHERE status='ready' AND contact_ok=0 AND {LIVE}
                         ORDER BY score DESC LIMIT ?""", (a.limit,)).fetchall()
    if not rows:
        print("no leads waiting for a contact")
        return
    print("contacts.py could not confirm these. Open each listing, then save the agent.\n")
    for r in rows:
        print(f"#{r['id']}  {r['address']}, {r['city'] or ''}  {money(r['price'])}  score {r['score']}")
        print(f"     why:   {'; '.join(targeting.reasons(r))}")
        print(f"     open:  {r['contact_url'] or r['url']}")
        print(f"     MLS#:  {r['mls_id'] or '-'}")
        if r["agent"] or r["office_phone"]:
            print(f"     known: {r['agent'] or '?'} | {r['broker'] or '?'} | office {r['office_phone'] or '?'}")
        print(f"     then:  outreach.py contact {r['id']} --email \"\" --phone \"\"\n")


def cmd_contact(c, a):
    print(actions.save_contact(c, a.id, a.agent or "", a.broker or "", a.email or "", a.phone or ""))


def cmd_next(c, a):
    held, who = targeting.held_agents(c), actions.sender(c)
    rows = c.execute(f"SELECT * FROM targets WHERE status='approved' AND {LIVE} ORDER BY score DESC").fetchall()
    ready, seen = 0, set()
    for r in rows[: a.limit]:
        problems = actions.blockers(r, held, who)
        if r["agent_key"] in seen:
            problems.append("Another packet for this agent goes first")
        seen.add(r["agent_key"])
        path, messages = actions.build_packet(c, r)
        channel = actions.best_channel(r)
        print("=" * 78)
        print(f"#{r['id']}  {r['address']}, {r['city'] or ''}  {money(r['price'])}  score {r['score']}")
        print(f"agent:   {r['agent'] or 'unknown'} | {r['broker'] or 'brokerage unknown'}")
        print(f"email:   {r['email'] or '-'}")
        print(f"phone:   {r['phone'] or '-'}" + (f"   (office line {r['office_phone']})" if r["office_phone"] else ""))
        print(f"listing: {r['url']}")
        print(f"why:     {'; '.join(targeting.reasons(r, actions.agent_count(c, r)))}")
        print(f"attach:  {path / 'before-after.jpg'}")
        if problems:
            print("NOT READY: " + "; ".join(problems))
        print(f"\n--- send by {channel} ---\n{messages[channel]}")
        if not problems:
            ready += 1
            print(f"then: outreach.py log {r['id']}\n")
        if a.open and sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
    print(f"{ready} ready to send, {len(rows) - ready} waiting" if rows else "nothing approved - run review.py")


def cmd_log(c, a):
    print(actions.log_sent(c, a.id, a.channel))


def cmd_reply(c, a):
    print(actions.log_reply(c, a.id, a.kind))


def cmd_sold(c, a):
    print(actions.mark_won(c, a.id, a.amount))


def cmd_deliver(c, a):
    print(actions.deliver(c, a.id))
    if a.sent:
        print(actions.mark_delivered(c, a.id))


def cmd_dead(c, a):
    print(actions.mark_dead(c, a.id))


def cmd_follow(c, a):
    print(actions.log_follow(c, a.id, a.channel))


def cmd_note(c, a):
    print(actions.add_note(c, a.id, " ".join(a.text)))


def cmd_due(c, a):
    rows = c.execute("""SELECT * FROM targets WHERE status='sent' AND next_follow_at<=?
                        AND gone_at IS NULL ORDER BY next_follow_at""", (db.now(),)).fetchall()
    if not rows:
        print("no follow-ups due")
    for r in rows:
        print(f"#{r['id']}  {r['address']}  {r['agent'] or ''}  {r['email'] or '-'}  {r['phone'] or '-'}  "
              f"(sent {r['sent_at'][:10]}, follow-ups {r['followups'] or 0})")
        print(f"     attach: {packet.folder(r) / 'before-after.jpg'}")
        print(f"     {packet.drafts(r, [], actions.sender(c))['follow_up']}")
        print(f"     then: outreach.py follow {r['id']}\n")


def cmd_status(c, a):
    counts = dict.fromkeys(actions.STAGES, 0)
    for r in c.execute("SELECT * FROM targets"):
        counts[actions.stage_of(r)] += 1
    for name, n in counts.items():
        print(f"{name:10} {n}")


def cmd_report(c, a):
    data = actions.report(c)
    for name, rows in data["groups"].items():
        print(f"\n{name:12} {'sent':>5} {'reply':>6} {'positive':>9} {'won':>4} {'reply%':>7} {'won%':>6}")
        for r in rows:
            print(f"{str(r['key'] if r['key'] is not None else '-'):12} {r['sent']:>5} {r['replied']:>6} "
                  f"{r['positive']:>9} {r['won']:>4} {r['replied'] / r['sent'] * 100:>6.1f}% "
                  f"{r['won'] / r['sent'] * 100:>5.1f}%")
    print(f"\ntotal sent {data['sent']} | won {data['won']} | agreed ${data['revenue']:,.0f} | "
          f"model cost ${data['cost']:.2f}")


def cmd_export(c, a):
    rows = c.execute("SELECT * FROM targets").fetchall()
    if not rows:
        print("nothing to export")
        return
    with open(a.path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rows[0].keys())
        w.writerows(tuple(r) for r in rows)
    print(f"{len(rows)} rows -> {a.path}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sender", help="set your name and mailing address")
    s.add_argument("--name", required=True)
    s.add_argument("--address", required=True)
    s = sub.add_parser("lookup", help="strong leads that need a contact")
    s.add_argument("--limit", type=int, default=15)
    s = sub.add_parser("contact", help="save an agent contact")
    s.add_argument("id", type=int)
    for flag in ("--agent", "--broker", "--email", "--phone"):
        s.add_argument(flag)
    s = sub.add_parser("next", help="build and show approved packets")
    s.add_argument("--limit", type=int, default=12)
    s.add_argument("--open", action="store_true", help="open each packet folder")
    sub.add_parser("due", help="show follow-ups due")
    sub.add_parser("report", help="conversion by channel, room, build type and region")
    sub.add_parser("status", help="leads in each stage")
    for name in ("log", "reply", "sold", "dead", "follow", "deliver"):
        s = sub.add_parser(name)
        s.add_argument("id", type=int)
        if name == "reply":
            s.add_argument("--kind", default="interested", choices=actions.REPLY_KINDS)
        if name in ("log", "follow"):
            s.add_argument("--channel", choices=actions.CHANNELS)
        if name == "sold":
            s.add_argument("--amount", type=float)
        if name == "deliver":
            s.add_argument("--sent", action="store_true", help="also log the files as delivered")
    s = sub.add_parser("note")
    s.add_argument("id", type=int)
    s.add_argument("text", nargs="+")
    s = sub.add_parser("export")
    s.add_argument("path")

    a = p.parse_args()
    c = db.conn()
    try:
        globals()[f"cmd_{a.cmd}"](c, a)
    except actions.ActionError as e:
        sys.exit(f"error: {e}")
    finally:
        c.close()


if __name__ == "__main__":
    try:
        main()
    except sqlite3.Error as e:
        sys.exit(f"db error: {e}")
