"""
Outage Early-Warning: DEMO v3, operations-console UI (ALL DATA INVENTED)

What this proves in miniature:
  1. Plain code (not the AI) counts the evidence and sets the confidence tier.
  2. The system gets more certain as evidence arrives over time (replay slider).
  3. Claude explains the evidence and drafts messages, but only when allowed.
  4. If Claude is unavailable or misbehaves, a plain template takes over.
  5. On thin evidence the system refuses to draft a customer message.
"""
import html as _html
import json
import random
import re
import time

import streamlit as st

# Change this if your account says the model name is not found.
MODEL = "claude-sonnet-5-5"

# ---------- 1. INVENTED DATA: each scenario is a replayable timeline ----------
TICKET_POOL = {
    "A": ["Walang internet since 9:05, red light sa router",
          "Internet down, restarted twice, nothing",
          "No connection at all. Is the whole street affected?",
          "Wala pong signal, ilang minuto na",
          "Router blinking red, can't connect to anything"],
    "C": ["Why was I charged twice this month? Please check my bill",
          "Sobra ang singil sa bill ko, dalawang beses ang charge",
          "My statement shows a duplicate charge, please fix",
          "Mali ang bill ko ngayong buwan, bakit may dagdag?",
          "Overcharged on my latest statement",
          "Internet is fine but my bill is wrong, charged for a service I cancelled"],
    "B": ["Router blinking red, can't connect to anything",
          "Slow internet lately, maybe Wi-Fi problem?",
          "Intermittent connection, drops every few minutes",
          "Hindi makapag-work from home, down ang net",
          "Connection keeps dropping since this morning"],
}


def frame(minute, silent, alarm, tickets, event, base, power=False, map_acc=None):
    f = dict(base)
    f.update(minute=minute, routers_silent=silent, alarm_seen=alarm,
             tickets_last_15min=tickets, power_utility_outage=power, event=event)
    if map_acc is not None:
        f["map_accuracy"] = map_acc
    return f


BASE_A = dict(routers_total=180, area="Cabinet 14, Riverside (fibre)", map_accuracy=0.95,
              similar_past_incidents=12, typical_repair_hours=2.5)
BASE_B = dict(routers_total=240, area="Tower 7, Hillside (fixed-wireless)", map_accuracy=0.70,
              similar_past_incidents=0, typical_repair_hours=None)

BASE_C = dict(routers_total=200, area="Metro East, many areas (not one cabinet)", map_accuracy=0.95,
              similar_past_incidents=0, typical_repair_hours=None)

FRAMES = {
    "A. Clean fibre cut": [
        frame(0, 0, False, 0, "Normal operation", BASE_A),
        frame(5, 40, False, 4, "Some routers stop checking in; a few tickets", BASE_A),
        frame(10, 171, False, 14, "Nearly all routers behind Cabinet 14 are silent", BASE_A),
        frame(15, 171, False, 26, "Ticket spike confirms the pattern", BASE_A),
        frame(40, 171, True, 58, "NOC alarm finally appears (typical delay today, assumption A3)", BASE_A),
    ],
    "B. Murky tower problem": [
        frame(0, 0, False, 0, "Normal operation", BASE_B),
        frame(10, 30, False, 3, "A few routers go quiet", BASE_B),
        frame(20, 70, False, 9, "29% silent, a few tickets, no alarm. Could be many things", BASE_B),
        frame(30, 95, False, 15, "Still no alarm. Some routers may just be failing to report", BASE_B),
        frame(40, 180, False, 24, "Power utility reports an outage in the area", BASE_B, power=True),
        frame(45, 180, False, 27, "Field team confirms which customers sit on Tower 7",
              BASE_B, power=True, map_acc=0.92),
        frame(50, 180, True, 31, "NOC tower alarm finally appears", BASE_B, power=True, map_acc=0.92),
    ],
    "C. Billing lookalike": [
        frame(0, 2, False, 3, "Normal operation, the usual billing questions", BASE_C),
        frame(10, 2, False, 18, "Complaints start rising after statements are emailed", BASE_C),
        frame(20, 3, False, 44, "Ticket spike across many areas; routers and alarms look healthy", BASE_C),
        frame(30, 3, False, 71, "Spike continues; the network is still clean", BASE_C),
        frame(45, 2, False, 52, "Billing team finds a duplicated-charge batch error", BASE_C),
    ],
}
SCENARIOS = list(FRAMES)


# ---------- 2. PLAIN-CODE RULES (the AI never sets the tier) ----------
BILLING_WORDS = ("bill", "charge", "statement", "singil", "bayad")


def billing_share(tickets):
    """Plain keyword check (the AI does this better, but this works with no AI)."""
    if not tickets:
        return 0.0
    hits = sum(any(w in t.lower() for w in BILLING_WORDS) for t in tickets)
    return hits / len(tickets)


def has_network_evidence(ev):
    return ev["routers_silent"] / ev["routers_total"] >= 0.25 or ev["alarm_seen"]


def score(ev):
    share = ev["routers_silent"] / ev["routers_total"]
    points, reasons = 0, []
    if share >= 0.7:
        points += 2
        reasons.append(f"{share:.0%} of routers silent (strong)")
    elif share >= 0.25:
        points += 1
        reasons.append(f"{share:.0%} of routers silent (partial: could be offline or just not reporting)")
    else:
        reasons.append(f"only {share:.0%} of routers silent")
    if ev["alarm_seen"]:
        points += 1
        reasons.append("network alarm present")
    else:
        reasons.append("no network alarm")
    if ev["tickets_last_15min"] >= 20:
        points += 1
        reasons.append(f"{ev['tickets_last_15min']} tickets in 15 min (spike)")
    else:
        reasons.append(f"{ev['tickets_last_15min']} tickets in 15 min (not a clear spike)")
    if ev["power_utility_outage"]:
        points += 1
        reasons.append("power utility confirms an outage in the area")
    if ev["map_accuracy"] >= 0.9:
        points += 1
        reasons.append(f"customer-to-equipment map {ev['map_accuracy']:.0%} accurate")
    else:
        reasons.append(f"customer-to-equipment map only {ev['map_accuracy']:.0%} accurate "
                       "(we may message the wrong people)")
    if points >= 4 and ev["map_accuracy"] >= 0.85:
        tier = "HIGH"
    elif points >= 2:
        tier = "MEDIUM"
    else:
        tier = "LOW"
    if tier != "LOW" and not has_network_evidence(ev):
        tier = "LOW"
        reasons.append("RULE: a ticket spike alone is never enough; there is no network evidence "
                       "(few silent routers, no alarm), so confidence is capped at LOW")
    return tier, reasons


def lead_time(frames):
    first_high = next((f["minute"] for f in frames if score(f)[0] == "HIGH"), None)
    alarm = next((f["minute"] for f in frames if f["alarm_seen"]), None)
    return first_high, alarm


# ---------- 3. FALLBACK (works with no AI at all) ----------
def fallback(ev, tier, reasons, tickets=()):
    out = {
        "source": "TEMPLATE FALLBACK (AI explanation unavailable)",
        "summary": f"{tier} confidence incident near {ev['area']}. Evidence: " + "; ".join(reasons) + ".",
        "what_to_check": ["Confirm the cause with the field team or NOC tools",
                          "Check for a power outage in the area",
                          "Verify which customers sit behind the affected equipment"],
        "sms_en": None, "sms_fil": None,
    }
    if tickets and not has_network_evidence(ev) and billing_share(tickets) >= 0.6:
        out["route_to"] = "billing"
    else:
        out["route_to"] = "NOC" if tier != "LOW" else "none"
    if tier == "HIGH":
        out["sms_en"] = ("We are aware of a service problem in your area and our team is working "
                         "on it. We will send an update as soon as we have one.")
    return out


# ---------- 4. CLAUDE STEP (with guardrails enforced in code) ----------
def ask_claude(ev, tier, reasons, tickets):
    import anthropic
    client = anthropic.Anthropic(api_key=st.secrets["ANTHROPIC_API_KEY"])
    prompt = f"""You help a telco NOC operator. Facts (computed by code, do not change them):
{json.dumps(ev)}
Confidence tier set by code: {tier}
Reasons: {reasons}
Sample customer tickets: {tickets}

Reply with ONLY a JSON object with these keys:
"summary": 2 plain sentences for the operator, saying what is known AND what is uncertain.
"what_to_check": list of 2-3 concrete checks that would confirm or rule out the cause.
"sms_en": a short customer SMS in English, or null.
"sms_fil": the same SMS in Filipino, or null.
"route_to": one of "NOC", "billing", "care", "none".
Rules:
- If tier is not HIGH, "sms_en" and "sms_fil" MUST be null.
- Never state a repair time unless typical_repair_hours is not null; if it is null, give no time at all.
- Never claim a cause as certain unless the tier is HIGH.
- Use "billing" only if the sample tickets are mostly about bills or charges AND the facts show no network
  evidence (few silent routers, no alarm). In that case say plainly in the summary that this does not look
  like a network fault."""
    msg = client.messages.create(model=MODEL, max_tokens=2000,
                                 messages=[{"role": "user", "content": prompt}])
    # The reply may start with a "thinking" block, so join only the text blocks.
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    data = json.loads(text[text.index("{"): text.rindex("}") + 1])
    if tier != "HIGH":
        data["sms_en"] = data["sms_fil"] = None
    if ev["typical_repair_hours"] is None:
        for key in ("sms_en", "sms_fil"):
            if data.get(key) and re.search(r"\d+\s*(hour|hr|oras|minute|min)", data[key], re.I):
                raise ValueError("Draft invented a time estimate")
    for key in ("summary", "what_to_check", "sms_en", "sms_fil"):
        data.setdefault(key, None)
    rt = data.get("route_to")
    if rt not in ("NOC", "billing", "care", "none"):
        rt = "NOC" if tier != "LOW" else "none"
    if rt == "billing" and has_network_evidence(ev):
        rt = "NOC"  # the AI may not talk us out of real network evidence
    data["route_to"] = rt
    data["source"] = "Claude"
    return data


def analyse(ev, tier, reasons, tickets, simulate_outage=False):
    try:
        if simulate_outage:
            raise RuntimeError("Simulated AI outage (sidebar switch is on)")
        return ask_claude(ev, tier, reasons, tickets)
    except Exception as e:  # missing key, API down, bad JSON, failed guardrail
        res = fallback(ev, tier, reasons, tickets)
        res["error"] = str(e)[:200]
        return res


# ---------- 4b. RESULTS MODEL (transparent arithmetic, invented inputs) ----------
DEFAULTS = dict(contact_pct=33, cost=2.50, defl_notified_pct=50, defl_today_pct=20,
                window=120, delay=3, ivr_delay=50, incidents_month=1500,
                running_cost=120000)


def _share_after(t, window):
    """Share of customer contacts that arrive after minute t (contacts spread evenly over the window)."""
    return max(0.0, window - t) / window


def incident_value(frames, p):
    first_high, alarm = lead_time(frames)
    if first_high is None or alarm is None:
        return None
    hi = next(f for f in frames if f["minute"] == first_high)
    contacts = hi["routers_total"] * p["contact_pct"] / 100
    sys_t = first_high + p["delay"]
    today_t = alarm + p["ivr_delay"]
    avoided_sys = (contacts * _share_after(sys_t, p["window"])
                   * p["defl_notified_pct"] / 100 * hi["map_accuracy"])
    avoided_today = contacts * _share_after(today_t, p["window"]) * p["defl_today_pct"] / 100
    net = avoided_sys - avoided_today
    per_incident = net * p["cost"]
    return dict(contacts=contacts, sys_t=sys_t, today_t=today_t, avoided_sys=avoided_sys,
                net=net, per_incident=per_incident,
                annual=per_incident * p["incidents_month"] * 12)


def early_broadcast(frames, p):
    """What if we had messaged customers at the very first sign instead of waiting for HIGH?"""
    r = incident_value(frames, p)
    first = next((f for f in frames if f["routers_silent"] > 0), None)
    if r is None or first is None:
        return None
    contacts = first["routers_total"] * p["contact_pct"] / 100
    early = (contacts * _share_after(first["minute"] + p["delay"], p["window"])
             * p["defl_notified_pct"] / 100 * first["map_accuracy"])
    extra = early - r["avoided_sys"]
    return dict(minute=first["minute"], extra_contacts=extra, extra_dollars=extra * p["cost"],
                wrongly_told=round(first["routers_total"] * (1 - first["map_accuracy"])))

# ---------- 5. UI: dark operations-console look (presentation only; logic above is unchanged) ----------
TIER_COL = {"HIGH": "#34D399", "MEDIUM": "#F5B83D", "LOW": "#7C8DAE"}
TIER_NOTE = {"HIGH": "Strong evidence. The system may draft a customer message.",
             "MEDIUM": "Some evidence. A human should check before anything is sent.",
             "LOW": "Thin evidence. No customer message is drafted."}
SCEN_INFO = {
    "A": ("Fibre cut behind one cabinet",
          "Routers behind Cabinet 14 go quiet within minutes and tickets spike. The picture becomes clear early, "
          "and there is repair history for this kind of fault."),
    "B": ("Murky problem at a fixed-wireless tower",
          "Evidence stays partial and ambiguous for a long time. Confidence only rises when the power utility "
          "reports an outage and the field team confirms which customers sit on Tower 7. There is no repair "
          "history, so no repair time is ever promised."),
    "C": ("Billing look-alike",
          "Tickets surge across many areas, but routers and alarms stay healthy. The system must not send an "
          "outage message, and should route the issue to billing."),
}
INCIDENT_ID = {"A": "INC-2041", "B": "INC-2042", "C": "INC-2043"}
FIL_STARTS = ("walang", "wala po", "sobra", "mali ang", "hindi ")
ROUTE_LABEL = {"NOC": ("Network operations", "teal"),
               "billing": ("Billing team (not a network fault)", "violet"),
               "care": ("Customer care", "blue"),
               "none": ("No action yet; keep watching", "slate")}

esc = _html.escape


def usd(x, dec=0):
    """Dollar amount safe to place inside HTML (the $ sign is written as an entity)."""
    return "&#36;" + f"{x:,.{dec}f}"


CSS = """<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
:root{--bg:#0A1020;--panel:#101A2E;--panel2:#16233E;--line:#22304F;--text:#E8EEF9;--muted:#8DA0C2;
--teal:#2DD4BF;--green:#34D399;--amber:#F5B83D;--red:#F4506B;--slate:#7C8DAE;--violet:#A78BFA;--blue:#60A5FA;}
html,body,.stApp,[class*="css"]{font-family:'Inter',system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;}
.stApp{background:radial-gradient(1100px 520px at 12% -8%,#15244a 0%,var(--bg) 58%);}
#MainMenu,footer,[data-testid="stToolbar"],[data-testid="stDecoration"],[data-testid="stStatusWidget"]{display:none!important;}
header[data-testid="stHeader"]{background:transparent;}
.block-container{padding-top:1.1rem;padding-bottom:2.5rem;max-width:1480px;}
[class*="st-key-p_"]{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px 20px 16px;
box-shadow:0 10px 30px rgba(0,0,0,.28);}
[class*="st-key-p_"] [data-testid="stMarkdownContainer"] p{margin:0;}
div[data-testid="stVerticalBlock"]{gap:.7rem;}
.hdr{display:flex;align-items:center;justify-content:space-between;padding:4px 2px 10px;}
.brand{display:flex;align-items:center;gap:14px;}
.bt{font-size:22px;font-weight:700;letter-spacing:-.01em;color:var(--text);line-height:1.15;}
.bs{font-size:13px;color:var(--muted);margin-top:2px;}
.chip{display:inline-flex;align-items:center;gap:6px;padding:4px 11px;border-radius:999px;font-size:12px;font-weight:600;
border:1px solid var(--line);color:var(--muted);background:rgba(255,255,255,.03);margin-left:8px;white-space:nowrap;}
.chip.amber{color:var(--amber);border-color:rgba(245,184,61,.45);background:rgba(245,184,61,.10);}
.chip.teal{color:var(--teal);border-color:rgba(45,212,191,.45);background:rgba(45,212,191,.10);}
.chip.green{color:var(--green);border-color:rgba(52,211,153,.45);background:rgba(52,211,153,.10);}
.chip.red{color:var(--red);border-color:rgba(244,80,107,.45);background:rgba(244,80,107,.10);}
.chip.violet{color:var(--violet);border-color:rgba(167,139,250,.45);background:rgba(167,139,250,.10);}
.chip.blue{color:var(--blue);border-color:rgba(96,165,250,.45);background:rgba(96,165,250,.10);}
.chip.slate{color:var(--slate);}
.chip.amber::before,.chip.teal::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor;}
.scen-t{font-size:15px;font-weight:600;color:var(--text);margin-top:6px;}
.scen-d{font-size:13.5px;line-height:1.5;color:var(--muted);margin:2px 0 14px;max-width:1100px;}
.ptitle{display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;}
.ptitle b{font-size:12px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);font-weight:700;}
.ptitle span{font-size:12.5px;color:var(--muted);}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:12px;margin-bottom:16px;}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:13px 15px 12px;position:relative;overflow:hidden;
box-shadow:0 8px 24px rgba(0,0,0,.22);}
.kpi .l{font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);font-weight:700;}
.kpi .v{font-size:27px;font-weight:800;letter-spacing:-.02em;margin-top:5px;line-height:1.1;color:var(--text);}
.kpi .v small{font-size:15px;font-weight:600;color:var(--muted);}
.kpi .s{font-size:12.5px;color:var(--muted);margin-top:4px;line-height:1.35;}
.kpi .bar{height:5px;border-radius:3px;background:#1d2a47;margin-top:8px;}
.kpi .bar i{display:block;height:100%;border-radius:3px;}
.kpi.glow::after{content:"";position:absolute;inset:0;pointer-events:none;border-radius:14px;box-shadow:inset 0 0 0 1.5px var(--c);opacity:.55;}
.inc{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;margin-bottom:6px;}
.inc .id{font-size:12px;font-weight:700;color:var(--teal);letter-spacing:.06em;}
.inc .ar{font-size:17px;font-weight:700;color:var(--text);margin-top:2px;}
.inc .ev{font-size:13.5px;color:var(--muted);margin-top:3px;line-height:1.4;}
.inc .min{font-size:30px;font-weight:800;color:var(--text);text-align:right;line-height:1;}
.inc .min small{display:block;font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);font-weight:700;margin-top:4px;}
.pulse{animation:pl 1.5s ease-in-out infinite alternate;}
.pulse2{animation:pl 1.5s ease-in-out .7s infinite alternate;}
@keyframes pl{from{opacity:.35}to{opacity:1}}
.hero{display:flex;align-items:center;gap:16px;margin-bottom:12px;}
.hero .t{font-size:40px;font-weight:800;letter-spacing:-.02em;line-height:1;}
.hero .n{font-size:13.5px;color:var(--muted);line-height:1.4;}
.meter{display:flex;gap:5px;margin-top:2px;}
.meter i{flex:1;height:10px;border-radius:5px;background:#1d2a47;}
.bands{display:flex;gap:5px;margin:5px 0 12px;font-size:11px;letter-spacing:.06em;color:var(--muted);font-weight:700;}
.bands span{border-top:1px solid var(--line);padding-top:4px;}
.ev-row{display:flex;align-items:center;gap:12px;padding:9px 0;border-top:1px solid var(--line);}
.ev-row .a{flex:1;min-width:0;}
.ev-row .t{font-size:14px;font-weight:600;color:var(--text);}
.ev-row .n{font-size:12.5px;color:var(--muted);margin-top:1px;line-height:1.35;}
.ev-row .v{font-size:13.5px;font-weight:700;color:var(--text);text-align:right;white-space:nowrap;}
.pips{display:flex;gap:4px;}
.pips i{width:14px;height:14px;border-radius:4px;background:#1d2a47;border:1px solid #2a3a5e;}
.pips i.on{background:var(--c);border-color:var(--c);}
.callout{border-radius:12px;padding:10px 13px;font-size:13.5px;line-height:1.5;margin-top:10px;border:1px solid var(--line);}
.callout.amber{background:rgba(245,184,61,.09);border-color:rgba(245,184,61,.4);color:#F8D58A;}
.callout.violet{background:rgba(167,139,250,.10);border-color:rgba(167,139,250,.4);color:#D4C8FD;}
.callout.red{background:rgba(244,80,107,.09);border-color:rgba(244,80,107,.4);color:#F9A8B7;}
.callout.teal{background:rgba(45,212,191,.08);border-color:rgba(45,212,191,.35);color:#9BEADD;}
.callout b{color:inherit;}
.tk{display:flex;gap:10px;align-items:flex-start;padding:10px 0;border-top:1px solid var(--line);}
.tk .tm{font-size:12px;color:var(--muted);width:62px;flex:none;padding-top:2px;}
.tk .tx{flex:1;font-size:14px;line-height:1.4;color:var(--text);}
.tk .tg{display:flex;gap:5px;flex:none;}
.tk .chip{margin-left:0;padding:2px 8px;font-size:11px;}
.empty{font-size:13.5px;color:var(--muted);padding:14px 0 4px;}
.src{display:flex;align-items:center;gap:8px;margin-bottom:10px;}
.ai-sum{font-size:15.5px;line-height:1.55;color:var(--text);}
.sec{font-size:11.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);font-weight:700;margin:14px 0 6px;}
.chk{display:flex;gap:10px;align-items:flex-start;padding:7px 0;font-size:14px;line-height:1.45;color:var(--text);}
.chk b{flex:none;width:22px;height:22px;border-radius:7px;background:rgba(45,212,191,.14);color:var(--teal);font-size:12px;
display:flex;align-items:center;justify-content:center;}
.hint{font-size:13.5px;color:var(--muted);line-height:1.5;margin:2px 0 12px;}
.phonewrap{display:flex;justify-content:center;padding:4px 0 8px;}
.phone{width:290px;border-radius:38px;background:#05080F;border:2px solid #2a3a5e;padding:14px 12px 16px;
box-shadow:0 18px 40px rgba(0,0,0,.45),inset 0 0 0 5px #0d1526;}
.phone .nt{width:84px;height:6px;border-radius:3px;background:#1b2a47;margin:0 auto 10px;}
.phone .sb{display:flex;justify-content:space-between;font-size:11px;color:#8DA0C2;padding:0 8px 8px;}
.phone .hd{text-align:center;padding:4px 0 10px;border-bottom:1px solid #1b2a47;}
.phone .hd .av{width:34px;height:34px;border-radius:50%;background:#14304A;color:var(--teal);font-weight:800;font-size:13px;
display:flex;align-items:center;justify-content:center;margin:0 auto 4px;}
.phone .hd .nm{font-size:12.5px;font-weight:600;color:var(--text);}
.phone .body{min-height:210px;padding:14px 4px 6px;display:flex;flex-direction:column;justify-content:flex-start;gap:8px;}
.bub{background:#E9EEF7;color:#0B1220;border-radius:18px 18px 18px 5px;padding:11px 13px;font-size:13.5px;line-height:1.45;max-width:94%;}
.stamp{font-size:11.5px;color:#8DA0C2;padding-left:6px;}
.lock{margin:auto;text-align:center;color:var(--muted);font-size:13px;line-height:1.5;padding:12px 8px;}
.lock .ic{font-size:26px;display:block;margin-bottom:6px;}
.status{font-size:12.5px;font-weight:700;padding:7px 10px;border-radius:10px;text-align:center;margin:6px 0 10px;}
.status.amber{background:rgba(245,184,61,.12);color:var(--amber);}
.status.green{background:rgba(52,211,153,.13);color:var(--green);}
.status.slate{background:rgba(124,141,174,.14);color:var(--slate);}
.tbl{width:100%;border-collapse:collapse;font-size:14px;}
.tbl th{font-size:11.5px;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);font-weight:700;text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);}
.tbl td{padding:11px 10px;border-bottom:1px solid var(--line);color:var(--text);vertical-align:top;}
.tbl tr:last-child td{border-bottom:none;}
.tbl td.num{font-variant-numeric:tabular-nums;white-space:nowrap;}
.note{font-size:12.5px;line-height:1.55;color:var(--muted);}
.stButton>button{border-radius:11px;font-weight:600;border:1px solid var(--line);background:var(--panel2);color:var(--text);}
.stButton>button:hover{border-color:var(--teal);color:var(--teal);}
.stButton>button[kind="primary"]{background:linear-gradient(180deg,#2DD4BF,#1fb5a2);color:#04201C;border:none;}
.stButton>button[kind="primary"]:hover{filter:brightness(1.08);color:#04201C;}
div[data-baseweb="tab-list"]{gap:10px;padding:4px 0 12px;}
div[data-baseweb="tab-highlight"],div[data-baseweb="tab-border"]{display:none!important;}
button[data-baseweb="tab"]{height:auto;padding:11px 26px;border-radius:12px;border:1px solid var(--line);background:var(--panel2);}
button[data-baseweb="tab"] p{font-size:16px;font-weight:700;color:var(--muted);}
button[data-baseweb="tab"]:hover{border-color:var(--teal);}
button[data-baseweb="tab"]:hover p{color:var(--text);}
button[data-baseweb="tab"][aria-selected="true"]{background:linear-gradient(180deg,#2DD4BF,#1fb5a2);border-color:transparent;box-shadow:0 6px 18px rgba(45,212,191,.28);}
button[data-baseweb="tab"][aria-selected="true"] p{color:#04201C;}
[data-testid="stExpander"] details{border:1px solid var(--line);border-radius:12px;background:var(--panel2);}
@media (max-width:1100px){.kpis{grid-template-columns:repeat(3,1fr);}}
.st-key-view_nav [data-testid="stWidgetLabel"]{display:none;}
.st-key-view_nav [role="radiogroup"]{gap:10px;background:transparent!important;border:none!important;padding:0!important;}
.st-key-view_nav button[data-variant="segmented_control"]{min-height:52px;padding:0 30px;border-radius:14px;border:1.5px solid #34466e;
background:var(--panel2);color:var(--text);box-shadow:0 4px 14px rgba(0,0,0,.25);}
.st-key-view_nav button[data-variant="segmented_control"] p{font-size:17px;font-weight:700;color:inherit!important;}
.st-key-view_nav button[data-variant="segmented_control"]:hover{border-color:var(--teal);}
.st-key-view_nav button[data-variant="segmented_control"][data-selected="true"]{background:linear-gradient(180deg,#2DD4BF,#1fb5a2);
color:#04201C;border-color:transparent;box-shadow:0 8px 22px rgba(45,212,191,.38);}
.xhead{margin:4px 0 14px;}
.xhead h2{font-family:Georgia,'Times New Roman',serif;font-size:36px;font-weight:400;color:var(--text);margin:0;letter-spacing:-.01em;line-height:1.15;}
.xhead p{font-size:15.5px;color:var(--muted);margin:8px 0 0;max-width:980px;line-height:1.55;}
.xcards{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin:4px 0 18px;}
.xcard{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:20px 24px 18px;box-shadow:0 10px 30px rgba(0,0,0,.28);container-type:inline-size;}
.xcard.main{border-top:5px solid var(--teal);}
.xcard .xl{font-size:12px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);font-weight:700;}
.xcard .xrow{display:flex;gap:24px;margin-top:14px;align-items:stretch;}
.xcard .xb{flex:1;min-width:0;}
.xcard .xb:first-child{flex:1.7;}
.xcard .xdiv{width:1px;background:var(--line);}
.xcard .xk{font-size:12.5px;color:var(--muted);font-weight:600;margin-bottom:6px;}
.xcard .xv{font-family:Georgia,'Times New Roman',serif;font-size:clamp(22px,9cqw,42px);line-height:1;color:var(--text);letter-spacing:-.02em;white-space:nowrap;}
.xcard .xv.sm{font-size:clamp(20px,7cqw,34px);color:var(--muted);}
.xcard .xn{font-size:12.5px;color:var(--muted);margin-top:7px;line-height:1.4;}
.xcard .xf{border-top:1px solid var(--line);margin-top:14px;padding-top:10px;font-size:13px;color:var(--muted);line-height:1.45;}
.xcard .xf b{color:var(--text);}
.xsum{font-size:16.5px;line-height:1.6;color:var(--text);max-width:1050px;margin:0 0 16px;}
</style>"""



EXEC_CSS = """<style>
:root{--bg:#F6F4EF;--panel:#FFFFFF;--panel2:#F1EEE6;--line:#DDD8CB;--text:#14213D;--muted:#5A6275;--teal:#0B7A75;--green:#0B7A75;
--amber:#B7791F;--red:#B3382C;--slate:#5A6275;--violet:#6D4BC4;--blue:#2563A8;}
.stApp{background:#F6F4EF!important;}
.stApp [data-testid="stMarkdownContainer"],.stApp [data-testid="stWidgetLabel"] *,.stApp summary *{color:#14213D;}
.kpi,[class*="st-key-p_"],.xcard{box-shadow:0 2px 14px rgba(20,33,61,.08)!important;}
.st-key-view_nav button[data-variant="segmented_control"]{background:#FFFFFF;border:1.5px solid #CFC9BA;color:#14213D;box-shadow:0 2px 8px rgba(20,33,61,.08);}
.st-key-view_nav button[data-variant="segmented_control"]:hover{border-color:#14213D;}
.st-key-view_nav button[data-variant="segmented_control"][data-selected="true"]{background:#14213D;color:#FFFFFF;border-color:#14213D;box-shadow:0 8px 20px rgba(20,33,61,.28);}
.stApp button[data-variant="segmented_control"] [data-testid="stMarkdownContainer"],.stApp button[data-variant="segmented_control"] p{color:inherit!important;}
.stApp button[data-variant="segmented_control"]{background:#FFFFFF;color:#14213D;border-color:#CFC9BA;}
.stApp button[data-variant="segmented_control"][data-selected="true"]{background:#0B7A75;color:#FFFFFF;border-color:#0B7A75;}
.st-key-view_nav button[data-variant="segmented_control"][data-selected="true"]{background:#14213D;border-color:#14213D;}
.stButton>button{background:#FFFFFF;color:#14213D;border:1px solid #CFC9BA;}
[data-testid="stExpander"] details{background:#FFFFFF!important;border:1px solid #DDD8CB!important;}
[data-testid="stExpander"] summary{background:#FFFFFF!important;border-radius:12px;}
[data-testid="stExpander"] summary:hover{background:#F1EEE6!important;}
[data-testid="stExpander"] summary *{color:#14213D!important;}
[data-testid="stNumberInput"] [data-baseweb="input"],[data-testid="stNumberInput"] [data-baseweb="base-input"]{background:#FFFFFF!important;border-color:#CFC9BA!important;}
[data-testid="stNumberInput"] input{background:#FFFFFF!important;color:#14213D!important;-webkit-text-fill-color:#14213D!important;}
[data-testid="stNumberInput"] button{background:#F1EEE6!important;color:#14213D!important;}
.callout.amber{color:#7A4E0C;} .callout.violet{color:#43308A;} .callout.red{color:#8A2A20;} .callout.teal{color:#085A56;}
.chip.slate{color:#5A6275;}
</style>"""


# ---------- 5b. HTML / SVG BUILDERS ----------
def evidence_rows(ev):
    """Structured version of the same rules score() applies, for display only (checked against score() in tests)."""
    share = ev["routers_silent"] / ev["routers_total"]
    t = ev["tickets_last_15min"]
    m = ev["map_accuracy"]
    rows = []
    if share >= 0.7:
        rows.append(("Routers silent", f"{share:.0%}", "Strong: nearly everything behind this equipment has stopped reporting", 2, 2))
    elif share >= 0.25:
        rows.append(("Routers silent", f"{share:.0%}", "Partial: could be offline, or just not reporting", 1, 2))
    else:
        rows.append(("Routers silent", f"{share:.0%}", "Not significant", 0, 2))
    rows.append(("Network alarm", "Present" if ev["alarm_seen"] else "None yet",
                 "The signal operations rely on today" if not ev["alarm_seen"] else "Raised by network monitoring",
                 1 if ev["alarm_seen"] else 0, 1))
    rows.append(("Ticket spike", f"{t} in 15 min",
                 "Spike (20 or more)" if t >= 20 else "Not a clear spike (below 20)", 1 if t >= 20 else 0, 1))
    rows.append(("Power utility", "Outage reported" if ev["power_utility_outage"] else "No report",
                 "External feed confirms an outage in the area" if ev["power_utility_outage"] else "Nothing reported (simulated feed)",
                 1 if ev["power_utility_outage"] else 0, 1))
    rows.append(("Customer-to-equipment map", f"{m:.0%} accurate",
                 "Reliable enough to message the right people" if m >= 0.9
                 else "Weak: we may message the wrong people", 1 if m >= 0.9 else 0, 1))
    return rows


def kpi(label, value, sub="", color=None, bar=None, glow=False):
    style = f' style="--c:{color}"' if color else ""
    vcol = f' style="color:{color}"' if color else ""
    b = f'<div class="bar"><i style="width:{bar*100:.0f}%;background:{color or "#7C8DAE"}"></i></div>' if bar is not None else ""
    return (f'<div class="kpi{" glow" if glow else ""}"{style}><div class="l">{label}</div>'
            f'<div class="v"{vcol}>{value}</div><div class="s">{sub}</div>{b}</div>')


def kpi_strip(ev, tier, pts):
    share = ev["routers_silent"] / ev["routers_total"]
    t = ev["tickets_last_15min"]
    cards = [
        kpi("Confidence", tier, f"{pts} of 6 evidence points", TIER_COL[tier], glow=True),
        kpi("Routers silent", f'{ev["routers_silent"]}<small> / {ev["routers_total"]}</small>',
            f"{share:.0%} of routers behind this equipment", "#F4506B" if share >= 0.25 else None, bar=share),
        kpi("Tickets, last 15 min", str(t), "Spike: 20 or more" if t >= 20 else "Below the spike threshold of 20",
            "#F5B83D" if t >= 20 else None),
        kpi("Network alarm", "ACTIVE" if ev["alarm_seen"] else "None yet", "Today's signal to operations",
            "#F4506B" if ev["alarm_seen"] else None),
        kpi("Power utility", "Outage" if ev["power_utility_outage"] else "No report", "External feed (simulated)",
            "#F5B83D" if ev["power_utility_outage"] else None),
        kpi("Equipment map", f'{ev["map_accuracy"]:.0%}', "Customers mapped to the right equipment",
            "#34D399" if ev["map_accuracy"] >= 0.9 else "#F5B83D"),
    ]
    return '<div class="kpis">' + "".join(cards) + "</div>"


def tier_hero(tier, pts):
    col = TIER_COL[tier]
    segs = []
    for i in range(1, 7):
        on = i <= pts
        segs.append(f'<i style="background:{col if on else ""}"></i>')
    return (f'<div class="hero"><div class="t" style="color:{col};text-shadow:0 0 28px {col}55">{tier}</div>'
            f'<div class="n">{TIER_NOTE[tier]}</div></div>'
            f'<div class="meter">{"".join(segs)}</div>'
            '<div class="bands"><span style="flex:1">LOW</span><span style="flex:2">MEDIUM</span><span style="flex:3">HIGH (needs map 85% or better)</span></div>')


def evidence_html(rows, tier):
    col = TIER_COL[tier]
    out = []
    for label, val, note, pts, mx in rows:
        pips = "".join(f'<i class="{"on" if k < pts else ""}"></i>' for k in range(mx))
        out.append(f'<div class="ev-row" style="--c:{col}"><div class="a"><div class="t">{esc(label)}</div>'
                   f'<div class="n">{esc(note)}</div></div><div class="v">{esc(val)}</div><div class="pips">{pips}</div></div>')
    return "".join(out)


def network_svg(choice, ev):
    letter = choice[0]
    total, silent = ev["routers_total"], ev["routers_silent"]
    tier = score(ev)[0]
    tcol = TIER_COL[tier]
    order = list(range(total))
    random.Random({"A": 11, "B": 22, "C": 33}[letter]).shuffle(order)
    silent_set = set(order[:silent])
    tickets = ev["tickets_last_15min"]
    W = 760
    s = []

    def dot(x, y, r, i):
        if i in silent_set:
            cls = "pulse" if i % 2 else "pulse2"
            return f'<circle class="{cls}" cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="#F4506B"/>'
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="#2DD4BF" fill-opacity=".8"/>'

    def pill(x, y, text, fill="#F5B83D", fg="#1a1204"):
        w = 10 + 7.2 * len(text)
        return (f'<rect x="{x - w/2:.1f}" y="{y - 11}" width="{w:.1f}" height="22" rx="11" fill="{fill}"/>'
                f'<text x="{x:.1f}" y="{y + 4.5}" text-anchor="middle" font-size="12" font-weight="700" fill="{fg}">{text}</text>')

    if letter in "AB":
        name, place = ("Cabinet 14", "Riverside, fibre") if letter == "A" else ("Tower 7", "Hillside, fixed wireless")
        H = 414
        s.append(f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Network map">')
        s.append('<rect x="318" y="8" width="124" height="30" rx="9" fill="#16233E" stroke="#2a3a5e"/>'
                 '<text x="380" y="28" text-anchor="middle" font-size="13" font-weight="600" fill="#C9D5EC">Core network</text>')
        s.append('<line x1="380" y1="38" x2="380" y2="64" stroke="#2a3a5e" stroke-width="2"/>')
        s.append(f'<rect x="240" y="64" width="280" height="56" rx="13" fill="#101A2E" stroke="{tcol}" stroke-width="2"/>'
                 f'<text x="380" y="87" text-anchor="middle" font-size="16" font-weight="700" fill="#E8EEF9">{name} · {place}</text>'
                 f'<text x="380" y="107" text-anchor="middle" font-size="13" fill="#8DA0C2">{silent} of {total} routers silent</text>')
        if tickets:
            s.append(pill(588, 92, f"{tickets} tickets"))
            s.append('<line x1="520" y1="92" x2="546" y2="92" stroke="#F5B83D" stroke-width="1.5" stroke-dasharray="3 3"/>')
        s.append('<line x1="380" y1="120" x2="380" y2="142" stroke="#2a3a5e" stroke-width="2"/>')
        s.append('<rect x="70" y="142" width="620" height="232" rx="18" fill="#ffffff" fill-opacity=".02" stroke="#22304F"/>')
        cols = 24 if total >= 240 else 20
        rows = -(-total // cols)
        dx, dy = 580 / cols, 204 / rows
        r = min(dx, dy) * 0.34
        for i in range(total):
            rr, cc = divmod(i, cols)
            x = 90 + dx / 2 + cc * dx + (dx / 4 if rr % 2 else -dx / 4)
            y = 154 + dy / 2 + rr * dy
            s.append(dot(x, y, r, i))
        ly = 398
    else:
        H = 414
        s.append(f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Network map">')
        s.append('<rect x="318" y="8" width="124" height="30" rx="9" fill="#16233E" stroke="#2a3a5e"/>'
                 '<text x="380" y="28" text-anchor="middle" font-size="13" font-weight="600" fill="#C9D5EC">Core network</text>')
        s.append('<line x1="380" y1="38" x2="380" y2="62" stroke="#2a3a5e" stroke-width="2"/>')
        cx = [125, 295, 465, 635]
        s.append(f'<line x1="{cx[0]}" y1="62" x2="{cx[-1]}" y2="62" stroke="#2a3a5e" stroke-width="2"/>')
        base_t, extra = divmod(tickets, 8)
        for g in range(8):
            colx = cx[g % 4]
            top = 92 if g < 4 else 236
            if g < 4:
                s.append(f'<line x1="{colx}" y1="62" x2="{colx}" y2="{top - 6}" stroke="#2a3a5e" stroke-width="2"/>')
            else:
                s.append(f'<line x1="{colx}" y1="{top - 16}" x2="{colx}" y2="{top - 8}" stroke="#2a3a5e" stroke-width="2"/>')
            n_sil = sum(1 for i in range(g * 25, g * 25 + 25) if i in silent_set)
            s.append(f'<rect x="{colx - 78}" y="{top - 8}" width="156" height="136" rx="14" fill="#ffffff" fill-opacity=".02" stroke="#22304F"/>')
            s.append(f'<text x="{colx - 66}" y="{top + 12}" font-size="13" font-weight="700" fill="#C9D5EC">Zone {g + 1}</text>')
            tg = base_t + (1 if g < extra else 0)
            if tg:
                s.append(pill(colx + 38, top + 8, f"{tg} tickets"))
            for k in range(25):
                rr, cc = divmod(k, 5)
                s.append(dot(colx - 40 + cc * 20, top + 38 + rr * 19, 6.2, g * 25 + k))
        ly = 398
    s.append(f'<circle cx="250" cy="{ly}" r="6" fill="#2DD4BF" fill-opacity=".8"/><text x="262" y="{ly + 4}" font-size="12.5" fill="#8DA0C2">Router reporting</text>')
    s.append(f'<circle cx="385" cy="{ly}" r="6" fill="#F4506B"/><text x="397" y="{ly + 4}" font-size="12.5" fill="#8DA0C2">Router silent</text>')
    s.append(f'<rect x="500" y="{ly - 8}" width="26" height="16" rx="8" fill="#F5B83D"/><text x="534" y="{ly + 4}" font-size="12.5" fill="#8DA0C2">Customer tickets</text>')
    s.append("</svg>")
    return "".join(s)


def timeline_svg(frames, cur):
    W, H = 760, 346
    L, R = 62, 24
    maxm = max(f["minute"] for f in frames)

    def X(m):
        return L + (W - L - R) * m / maxm

    lvl_y = {"HIGH": 50, "MEDIUM": 84, "LOW": 118}
    tiers = [(f["minute"], score(f)[0]) for f in frames]
    first_high, alarm = lead_time(frames)
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Confidence timeline">']
    s.append('<text x="0" y="16" font-size="11.5" font-weight="700" letter-spacing="1" fill="#8DA0C2">CONFIDENCE</text>')
    for name, y in lvl_y.items():
        s.append(f'<line x1="{L}" y1="{y}" x2="{W - R}" y2="{y}" stroke="#22304F" stroke-dasharray="2 5"/>')
        s.append(f'<text x="{L - 10}" y="{y + 4}" text-anchor="end" font-size="11.5" font-weight="700" fill="{TIER_COL[name]}">{name}</text>')

    def step_path(pts):
        d = ""
        for i, (m, t) in enumerate(pts):
            y = lvl_y[t]
            if i == 0:
                d += f"M{X(m):.1f},{y}"
            else:
                d += f" H{X(m):.1f} V{y}"
        return d

    s.append(f'<path d="{step_path(tiers)}" fill="none" stroke="#2a3a5e" stroke-width="2.5" stroke-dasharray="4 5"/>')
    shown = [(m, t) for m, t in tiers if m <= cur]
    if shown:
        d = step_path(shown) + f" H{X(cur):.1f}"
        s.append(f'<path d="{d}" fill="none" stroke="#2DD4BF" stroke-width="3.2" stroke-linejoin="round"/>')
    for m, t in tiers:
        if m <= cur:
            s.append(f'<circle cx="{X(m):.1f}" cy="{lvl_y[t]}" r="6.5" fill="{TIER_COL[t]}" stroke="#0A1020" stroke-width="2"/>')
        else:
            s.append(f'<circle cx="{X(m):.1f}" cy="{lvl_y[t]}" r="5" fill="none" stroke="#2a3a5e" stroke-width="2"/>')
    if first_high is not None and cur >= first_high:
        s.append(f'<text x="{X(first_high) - 14:.1f}" y="{lvl_y["HIGH"] + 4}" text-anchor="end" font-size="12" font-weight="700" fill="#34D399">'
                 f'System reaches HIGH · min {first_high}</text>')
    s.append(f'<line x1="{X(cur):.1f}" y1="26" x2="{X(cur):.1f}" y2="316" stroke="#E8EEF9" stroke-opacity=".55" stroke-dasharray="3 4"/>')
    s.append(f'<text x="{min(X(cur), W - 6):.1f}" y="338" text-anchor="{"end" if X(cur) > W - 90 else "middle"}" font-size="12" font-weight="700" fill="#E8EEF9">Now · min {cur}</text>')
    ly = 176
    s.append(f'<text x="0" y="{ly - 18}" font-size="11.5" font-weight="700" letter-spacing="1" fill="#8DA0C2">HEAD START</text>')
    s.append(f'<line x1="{L}" y1="{ly}" x2="{W - R}" y2="{ly}" stroke="#22304F"/>')
    if alarm is not None and cur >= alarm:
        ax = X(alarm)
        s.append(f'<path d="M{ax - 8:.1f},{ly} L{ax:.1f},{ly - 8} L{ax + 8:.1f},{ly} L{ax:.1f},{ly + 8} Z" fill="#F4506B"/>')
        s.append(f'<text x="{min(ax, W - 6):.1f}" y="{ly + 24}" text-anchor="{"end" if ax > W - 110 else "middle"}" font-size="12" font-weight="700" fill="#F4506B">NOC alarm · min {alarm}</text>')
        if first_high is not None and cur >= first_high and alarm > first_high:
            fx = X(first_high)
            s.append(f'<line x1="{fx:.1f}" y1="{ly}" x2="{ax - 10:.1f}" y2="{ly}" stroke="#2DD4BF" stroke-width="4" stroke-linecap="round"/>')
            s.append(f'<circle cx="{fx:.1f}" cy="{ly}" r="6" fill="#34D399"/>')
            s.append(f'<text x="{(fx + ax) / 2:.1f}" y="{ly - 12}" text-anchor="middle" font-size="12.5" font-weight="700" fill="#2DD4BF">'
                     f'{alarm - first_high} min head start</text>')
    elif first_high is not None and cur >= first_high:
        s.append(f'<circle cx="{X(first_high):.1f}" cy="{ly}" r="6" fill="#34D399"/>')
        fx = X(first_high)
        if fx > W * 0.6:
            s.append(f'<text x="{fx - 14:.1f}" y="{ly + 4}" text-anchor="end" font-size="12" fill="#8DA0C2">waiting for the NOC alarm</text>')
        else:
            s.append(f'<text x="{fx + 14:.1f}" y="{ly + 4}" font-size="12" fill="#8DA0C2">waiting for the NOC alarm</text>')
    elif first_high is None and cur >= maxm:
        s.append(f'<text x="{L + 8}" y="{ly + 4}" font-size="12.5" fill="#8DA0C2">Never reaches HIGH in this incident</text>')
    # evidence panel
    base, hh = 298, 66
    s.append(f'<text x="0" y="222" font-size="11.5" font-weight="700" letter-spacing="1" fill="#8DA0C2">EVIDENCE</text>')
    s.append(f'<line x1="{L}" y1="{base}" x2="{W - R}" y2="{base}" stroke="#22304F"/>')
    s.append(f'<text x="{L - 10}" y="{base + 4}" text-anchor="end" font-size="11" fill="#8DA0C2">0</text>')
    s.append(f'<text x="{L - 10}" y="{base - hh + 4}" text-anchor="end" font-size="11" fill="#8DA0C2">100%</text>')
    maxt = max(max(f["tickets_last_15min"] for f in frames), 1)
    for f in frames:
        x = X(f["minute"])
        bh = f["tickets_last_15min"] / maxt * hh
        if f["minute"] <= cur:
            s.append(f'<rect x="{x - 8:.1f}" y="{base - bh:.1f}" width="16" height="{bh:.1f}" rx="3" fill="#F5B83D" fill-opacity=".85"/>')
        s.append(f'<text x="{x:.1f}" y="{base + 14}" text-anchor="middle" font-size="11" fill="#8DA0C2">{f["minute"]}</text>')
    pts = [(X(f["minute"]), base - f["routers_silent"] / f["routers_total"] * hh) for f in frames if f["minute"] <= cur]
    if pts:
        line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        s.append(f'<polygon points="{pts[0][0]:.1f},{base} {line} {pts[-1][0]:.1f},{base}" fill="#F4506B" fill-opacity=".16"/>')
        s.append(f'<polyline points="{line}" fill="none" stroke="#F4506B" stroke-width="2.6" stroke-linejoin="round"/>')
        for x, y in pts:
            s.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="#F4506B"/>')
    s.append('<rect x="470" y="212" width="12" height="12" rx="3" fill="#F4506B"/><text x="488" y="222" font-size="11.5" fill="#8DA0C2">% routers silent</text>')
    s.append('<rect x="608" y="212" width="12" height="12" rx="3" fill="#F5B83D"/><text x="626" y="222" font-size="11.5" fill="#8DA0C2">Tickets, 15 min</text>')
    s.append("</svg>")
    return "".join(s)


def tickets_html(tickets, ev):
    if not tickets:
        return '<div class="empty">No unusual ticket volume right now.</div>'
    offs = [1, 3, 6, 9]
    out = []
    for i, t in enumerate(tickets):
        low = t.lower()
        bill = any(w in low for w in BILLING_WORDS)
        fil = low.startswith(FIL_STARTS)
        tags = (f'<span class="chip {"violet" if bill else "blue"}">{"Billing" if bill else "Network"}</span>'
                f'<span class="chip slate">{"FIL" if fil else "EN"}</span>')
        out.append(f'<div class="tk"><div class="tm">{offs[i % 4]} min ago</div><div class="tx">{esc(t)}</div><div class="tg">{tags}</div></div>')
    return "".join(out)


def phone_html(state, text="", recipients=0, note=""):
    bodies = {
        "blocked": f'<div class="lock"><span class="ic">&#128274;</span>{esc(text)}</div>',
        "idle": f'<div class="lock"><span class="ic">&#9993;</span>{esc(text)}</div>',
    }
    if state in bodies:
        body = bodies[state]
    else:
        body = f'<div class="bub">{esc(text)}</div><div class="stamp">Service alert · now</div>'
    stat = ""
    if state == "draft":
        stat = '<div class="status amber">Awaiting operator approval</div>'
    elif state == "approved":
        stat = f'<div class="status green">Approved. Would reach {recipients} customers (simulated)</div>'
    elif state == "held":
        stat = '<div class="status slate">Held by the operator</div>'
    return ('<div class="phonewrap"><div class="phone"><div class="nt"></div>'
            '<div class="sb"><span>9:41</span><span>5G</span></div>'
            '<div class="hd"><div class="av">SA</div><div class="nm">Service Alerts</div></div>'
            f'<div class="body">{body}</div></div></div>{stat}'
            + (f'<div class="note" style="margin:8px 0 14px">{esc(note)}</div>' if note else ""))


def html_table(headers, rows):
    h = "".join(f"<th>{esc(x)}</th>" for x in headers)
    b = "".join("<tr>" + "".join(f'<td class="num">{c}</td>' if i else f"<td>{c}</td>" for i, c in enumerate(r)) + "</tr>"
                for r in rows)
    return f'<table class="tbl"><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>'


def xcard(label, blocks, foot="", main=False):
    """Executive summary card. blocks = [(small label, big value, note, 'big'|'sm'), ...]"""
    parts = []
    for i, (k, v, n, size) in enumerate(blocks):
        if i:
            parts.append('<div class="xdiv"></div>')
        parts.append(f'<div class="xb"><div class="xk">{k}</div><div class="xv{" sm" if size == "sm" else ""}">{v}</div>'
                     f'<div class="xn">{n}</div></div>')
    f = f'<div class="xf">{foot}</div>' if foot else ""
    return f'<div class="xcard{" main" if main else ""}"><div class="xl">{label}</div><div class="xrow">{"".join(parts)}</div>{f}</div>'


def arrival_svg(r, p):
    """Light-theme chart for the executive view: when customers hear, today vs with the system."""
    W, H = 1240, 232
    L, Rr = 20, 20
    win = p["window"]
    NAVY, MUTED, TEAL, AMBER = "#14213D", "#5A6275", "#0B7A75", "#B7791F"

    def X(m):
        return L + (W - L - Rr) * min(m, win) / win

    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="When customers would hear">']
    s.append(f'<text x="{L}" y="18" font-size="13" fill="{MUTED}">Customer contacts arrive evenly over {win} minutes (assumption)</text>')
    s.append(f'<rect x="{L}" y="30" width="{W - L - Rr}" height="62" rx="8" fill="{NAVY}" fill-opacity=".07"/>')
    rows = [("The system's message", r["sys_t"], TEAL, 112, "#FFFFFF"), ("Today's first customer information", r["today_t"], AMBER, 158, "#FFFFFF")]
    for label, t, col, y, ink in rows:
        left = _share_after(t, win)
        s.append(f'<rect x="{X(t):.1f}" y="{y}" width="{max(X(win) - X(t), 2):.1f}" height="30" rx="8" fill="{col}"/>')
        s.append(f'<line x1="{X(t):.1f}" y1="30" x2="{X(t):.1f}" y2="{y + 30}" stroke="{col}" stroke-width="2"/>')
        txt = f"{label}: minute {t:.0f}  ·  {left:.0%} of contacts still to come"
        if X(win) - X(t) > 640:
            s.append(f'<text x="{X(t) + 14:.1f}" y="{y + 20}" font-size="14" font-weight="700" fill="{ink}">{txt}</text>')
        else:
            s.append(f'<text x="{X(t) - 12:.1f}" y="{y + 20}" text-anchor="end" font-size="14" font-weight="700" fill="{col}">{txt}</text>')
    for m in range(0, win + 1, 30):
        s.append(f'<text x="{X(m):.1f}" y="210" text-anchor="middle" font-size="12" fill="{MUTED}">{m}</text>')
    s.append(f'<text x="{W / 2}" y="228" text-anchor="middle" font-size="12.5" fill="{MUTED}">minutes since the first sign of trouble</text>')
    s.append("</svg>")
    return "".join(s)


# ---------- 5c. SCREEN ----------
def _mins():
    ch = st.session_state.get("scenario") or SCENARIOS[0]
    return [f["minute"] for f in FRAMES[ch]]


VIEWS = ["Operations console", "Business impact"]


def _on_scenario():
    ss = st.session_state
    if ss.get("scenario") is None:          # clicking the selected option again would clear it: put it back
        ss["scenario"] = ss.get("_last_scen", SCENARIOS[0])
        return
    if ss["scenario"] != ss.get("_last_scen"):
        ss["minute"] = _mins()[0]
        ss["playing"] = False
    ss["_last_scen"] = ss["scenario"]


def _on_view():
    ss = st.session_state
    if ss.get("view") is None:
        ss["view"] = ss.get("_last_view", VIEWS[0])
    ss["_last_view"] = ss["view"]
    ss["playing"] = False


def _step(d):
    ss = st.session_state
    m = _mins()
    i = m.index(ss["minute"]) if ss.get("minute") in m else 0
    ss["minute"] = m[max(0, min(len(m) - 1, i + d))]
    ss["playing"] = False


def _play():
    ss = st.session_state
    m = _mins()
    ss["playing"] = True
    if ss.get("minute") == m[-1]:
        ss["minute"] = m[0]


def _pause():
    st.session_state["playing"] = False


def _decide(k, v):
    st.session_state[k] = v


def _reset():
    for k in list(st.session_state.keys()):
        del st.session_state[k]


def title(left, right=""):
    return f'<div class="ptitle"><b>{left}</b><span>{right}</span></div>'


def ai_result_html(res):
    is_ai = res["source"] == "Claude"
    chip = ('<span class="chip teal">Source: Claude</span>' if is_ai else
            '<span class="chip amber">Plain template, no AI</span>')
    parts = [f'<div class="src">{chip}</div>']
    if res.get("error"):
        if "secret" in res["error"].lower():
            res = dict(res, error="The AI service key is not available in this environment.")
        parts.append('<div class="callout amber"><b>The AI step failed safely.</b> The plain template took over, so the '
                     f'operator still gets a usable answer. Reason: {esc(res["error"])}</div>')
    parts.append(f'<div class="ai-sum" style="margin-top:10px">{esc(res["summary"] or "")}</div>')
    checks = res.get("what_to_check") or []
    if checks:
        parts.append('<div class="sec">What to check</div>')
        for i, c in enumerate(checks, 1):
            parts.append(f'<div class="chk"><b>{i}</b><span>{esc(str(c))}</span></div>')
    label, col = ROUTE_LABEL.get(res.get("route_to"), ROUTE_LABEL["none"])
    parts.append(f'<div class="sec">Suggested routing</div><span class="chip {col}" style="margin-left:0;font-size:13px;padding:5px 13px">{esc(label)}</span>')
    return "".join(parts)


def render_console(choice, frames, ev, tier, reasons, tickets, sim_fail, minute):
    ss = st.session_state
    letter = choice[0]
    rows = evidence_rows(ev)
    pts = sum(r[3] for r in rows)
    st.markdown(kpi_strip(ev, tier, pts), unsafe_allow_html=True)

    key = f"res_{choice}_{minute}_{sim_fail}"
    dk = "dec_" + key

    left, right = st.columns([3, 2], gap="medium")
    with left:
        with st.container(key="p_map"):
            st.markdown(
                f'<div class="inc"><div><div class="id">{INCIDENT_ID[letter]}</div>'
                f'<div class="ar">{esc(ev["area"])}</div><div class="ev">{esc(ev["event"])}</div></div>'
                f'<div class="min">{minute}<small>minutes in</small></div></div>' + network_svg(choice, ev),
                unsafe_allow_html=True)
        with st.container(key="p_tl"):
            st.markdown(title("How confidence builds over the incident", "Replay: move the slider or press Play")
                        + timeline_svg(frames, minute)
                        + '<div class="note" style="margin-top:6px">All times and counts are invented for illustration. '
                          "The head start compares the system with the moment a network alarm appears in this simulation, "
                          "not with real NOC data.</div>", unsafe_allow_html=True)
        with st.container(key="p_ai"):
            st.markdown(title("AI operator assistant", "Explains and drafts. Never sets the confidence."),
                        unsafe_allow_html=True)
            if st.button("Analyse with AI", type="primary", key="analyse_btn"):
                with st.spinner("Asking Claude to explain the evidence..."):
                    ss[key] = analyse(ev, tier, reasons, tickets, sim_fail)
            res = ss.get(key)
            if res:
                st.markdown(ai_result_html(res), unsafe_allow_html=True)
            else:
                st.markdown('<div class="hint" style="margin-top:10px">Claude reads the evidence the code has counted, explains it '
                            "in plain language, suggests what to check, and drafts the customer message when confidence is HIGH.</div>",
                            unsafe_allow_html=True)
    with right:
        with st.container(key="p_ev"):
            extra = ""
            if any(r.startswith("RULE:") for r in reasons):
                extra = ('<div class="callout amber"><b>Safety rule applied.</b> A ticket spike alone is never enough. '
                         "There is no network evidence (few silent routers, no alarm), so confidence is capped at LOW.</div>")
            st.markdown(title("Why this confidence", "Counted by plain code, not by the AI")
                        + tier_hero(tier, pts) + evidence_html(rows, tier) + extra, unsafe_allow_html=True)
        with st.container(key="p_tk"):
            t = ev["tickets_last_15min"]
            hint = ""
            bs = billing_share(tickets)
            if tickets and bs >= 0.6 and not has_network_evidence(ev):
                hint = (f'<div class="callout violet"><b>Looks like billing, not network.</b> {bs:.0%} of the sample tickets '
                        "mention bills or charges and the network looks healthy. Send it to billing and do not send an outage "
                        "message.</div>")
            st.markdown(title("Customer tickets", f"{t} in the last 15 min") + tickets_html(tickets, ev) + hint,
                        unsafe_allow_html=True)
        with st.container(key="p_msg"):
            st.markdown(title("Customer message", "Draft for operator approval"), unsafe_allow_html=True)
            lang = st.segmented_control("Language", ["English", "Filipino"], default="English", key="lang",
                                        label_visibility="collapsed") or "English"
            res = ss.get(key)
            state, text, note = "idle", "Run the AI analysis to draft a message.", ""
            if tier != "HIGH":
                state, text = "blocked", f"Confidence is {tier}. The system will not draft a customer message below HIGH."
            elif res and not res.get("sms_en"):
                state, text = "blocked", "No message drafted. The evidence is not strong enough."
            elif res:
                text = res["sms_en"]
                if lang == "Filipino":
                    if res.get("sms_fil"):
                        text = res["sms_fil"]
                        note = "Filipino draft needs human review before sending. "
                    else:
                        note = "Filipino draft is not available in template mode. Showing English. "
                state = ss.get(dk, "draft")
                if ev["typical_repair_hours"] is None:
                    note += "No repair time stated: not enough history to estimate one honestly."
            st.markdown(phone_html(state, text, ev["routers_silent"], note), unsafe_allow_html=True)
            if state in ("draft", "approved", "held"):
                a, h = st.columns(2)
                a.button("Approve (simulated send)", type="primary", key="approve_btn", on_click=_decide, args=(dk, "approved"),
                         use_container_width=True)
                h.button("Hold", key="hold_btn", on_click=_decide, args=(dk, "held"), use_container_width=True)
                st.markdown('<div class="note">Nothing is actually sent. In production this step would send.</div>',
                            unsafe_allow_html=True)



def header_html(subtitle):
    return (
        '<div class="hdr"><div class="brand">'
        '<svg width="40" height="40" viewBox="0 0 36 36"><rect width="36" height="36" rx="10" fill="#14304A"/>'
        '<path d="M9.5 15a12 12 0 0 1 17 0" fill="none" stroke="#2DD4BF" stroke-width="2.4" stroke-linecap="round"/>'
        '<path d="M13.2 18.8a6.8 6.8 0 0 1 9.6 0" fill="none" stroke="#2DD4BF" stroke-width="2.4" stroke-linecap="round" opacity=".7"/>'
        '<circle cx="18" cy="23.5" r="2.6" fill="#F4506B"/></svg>'
        f'<div><div class="bt">Outage Early-Warning</div><div class="bs">{subtitle}</div></div></div>'
        '<div><span class="chip amber">SIMULATED DATA</span><span class="chip">Nothing is sent to customers</span></div></div>')


def render_impact(choice, frames):
    top = st.container()
    p = dict(DEFAULTS)
    with st.expander("Assumptions behind these numbers (change them and watch the results move)"):
        a1, a2 = st.columns(2)
        p["contact_pct"] = a1.number_input("Affected customers who contact care (%)", 5, 100, DEFAULTS["contact_pct"])
        p["cost"] = a2.number_input("Cost per care contact ($)", 0.5, 20.0, DEFAULTS["cost"], 0.5)
        p["defl_notified_pct"] = a1.number_input("Contacts avoided when told before they call (%)", 0, 100, DEFAULTS["defl_notified_pct"])
        p["defl_today_pct"] = a2.number_input("Contacts avoided by today's generic phone message (%)", 0, 100, DEFAULTS["defl_today_pct"])
        p["window"] = a1.number_input("Minutes over which contacts arrive", 30, 480, DEFAULTS["window"])
        p["delay"] = a2.number_input("Minutes from HIGH to customer message (approval + delivery)", 0, 30, DEFAULTS["delay"])
        p["ivr_delay"] = a1.number_input("Minutes from NOC alarm to today's first customer information", 0, 240, DEFAULTS["ivr_delay"])
        p["incidents_month"] = a2.number_input("Network incidents per month", 100, 10000, DEFAULTS["incidents_month"], 100)
        p["running_cost"] = a1.number_input("Annual running cost: SMS and AI ($)", 0, 2000000, DEFAULTS["running_cost"], 10000)

    r = incident_value(frames, p)
    name = SCEN_INFO[choice[0]][0]
    inc_m = p["incidents_month"]
    inc_y = inc_m * 12
    with top:
        st.markdown(f'<div class="xhead"><h2>Business impact</h2><p>Estimated care-cost saving from telling customers early, '
                    f'for the scenario selected: <b>{esc(name)}</b>. Illustrative figures; the 90-day pilot replaces each '
                    "assumption with a measured number.</p></div>", unsafe_allow_html=True)
        if r is None:
            naive = next((f for f in frames if f["tickets_last_15min"] >= 20), None)
            if naive:
                st.markdown(
                    '<div class="callout violet"><b>The wrong alert avoided.</b> A detector that only watches complaint volume '
                    f"would have raised an outage alert at minute {naive['minute']} and told about {naive['routers_total']} "
                    "customers there is a network problem when there is none. This system held back and flagged it as a likely "
                    "billing issue. No savings are claimed here; the value is the wrong alert avoided.</div>",
                    unsafe_allow_html=True)
            else:
                st.markdown('<div class="callout teal">This incident never reaches HIGH confidence in the replay, so no value is claimed.</div>',
                            unsafe_allow_html=True)
        else:
            month = r["per_incident"] * inc_m
            year = r["per_incident"] * inc_m * 12
            net_year = year - p["running_cost"]
            share = r["net"] / r["contacts"]
            st.markdown(f'<div class="xsum">Customers would hear at about <b>minute {r["sys_t"]:.0f}</b> instead of minute '
                        f'<b>{r["today_t"]:.0f}</b>. That avoids about <b>{share:.0%}</b> of the contacts an incident like this '
                        f'creates. If every incident looked like this one, the saving is about <b>{usd(year)} a year</b> '
                        "before running costs.</div>", unsafe_allow_html=True)
            cards = [
                xcard("Per incident",
                      [("Estimated cost saved", usd(r["per_incident"]), "Care cost avoided", "big"),
                       ("Contacts avoided", f'{r["net"]:.0f}', f'of {r["contacts"]:.0f} expected', "sm")], main=True),
                xcard("Per month",
                      [("Estimated cost saved", usd(month), "Before running costs", "big"),
                       ("Estimated incidents", f"{inc_m:,}", "a month", "sm")], main=True),
                xcard("Per year",
                      [("Estimated cost saved", usd(year), "Before running costs", "big"),
                       ("Estimated incidents", f"{inc_y:,}", "a year", "sm")],
                      foot=f"After running costs of about {usd(p['running_cost'])} a year: <b>{usd(net_year)}</b>", main=True),
            ]
            st.markdown('<div class="xcards">' + "".join(cards) + "</div>", unsafe_allow_html=True)
            with st.container(key="p_i1"):
                st.markdown(title("When customers hear", "Why earlier messages avoid contacts")
                            + arrival_svg(r, p)
                            + f'<div class="note">Contacts are assumed to arrive evenly over {p["window"]} minutes, so every minute '
                              "earlier removes a slice of them.</div>", unsafe_allow_html=True)

        with st.container(key="p_i2"):
            rows = []
            for nm, fr in FRAMES.items():
                v = incident_value(fr, p)
                if v:
                    rows.append([esc(nm), f"{v['sys_t']:.0f}", f"{v['today_t']:.0f}", f"{v['net']:.1f}", usd(v["per_incident"]),
                                 usd(v["per_incident"] * inc_m), usd(v["annual"])])
            st.markdown(title("Scenarios side by side", f"Assumes {inc_m:,} incidents a month, every one like the scenario") + html_table(
                ["Scenario", "Customers hear at (min)", "Today's first info at (min)", "Contacts avoided", "Saved per incident",
                 "Saved per month", "Saved per year"], rows)
                + '<div class="note" style="margin-top:10px">Reference: the Part 1 model assumed about 35% of outage contacts avoided, '
                  "about $0.95M a year gross, for 1,500 incidents a month. Scenario A lands close to that because this timeline "
                  "model was built to be consistent with it. That is a consistency check, not independent evidence. Scenario B is "
                  "lower because its map is less accurate and the evidence arrives later. Running costs are shown separately "
                  "on the yearly card above.</div>".replace("$", "&#36;"), unsafe_allow_html=True)

        eb = early_broadcast(frames, p)
        if eb:
            with st.container(key="p_i3"):
                cards = [kpi(f"Extra contacts avoided by messaging at minute {eb['minute']}", f"{eb['extra_contacts']:.1f}",
                             f"About {usd(eb['extra_dollars'])}"),
                         kpi("Customers possibly told wrongly at that moment", f"{eb['wrongly_told']}",
                             "People not affected who would still get the message", "#B3382C")]
                st.markdown(title("Why not message at the first sign of trouble?")
                            + '<div class="kpis" style="grid-template-columns:repeat(2,1fr)">' + "".join(cards) + "</div>"
                            + '<div class="note" style="margin-top:10px">Waiting for stronger evidence costs little in this model, while '
                              "a wrong message goes to people who are not affected. This ignores the chance the first sign is a false "
                              "alarm, which would make early messaging look worse. The right threshold must be set from real incident "
                              "history.</div>", unsafe_allow_html=True)


def main():
    st.set_page_config(page_title="Outage Early-Warning", page_icon="\U0001F4E1", layout="wide",
                       initial_sidebar_state="collapsed")
    st.markdown(CSS, unsafe_allow_html=True)
    ss = st.session_state
    if "_goto" in ss:
        ss["minute"] = ss.pop("_goto")

    with st.sidebar:
        st.markdown("### Demo controls")
        sim_fail = st.checkbox("Simulate an AI outage (tests the fallback)", key="sim_fail")
        st.button("Reset demo", on_click=_reset)
        st.caption("All data is invented. Nothing is sent to customers.")

    hdr = st.empty()

    cn, cs = st.columns([5, 6], vertical_alignment="center")
    with cn:
        with st.container(key="view_nav"):
            view = st.segmented_control("View", VIEWS, default=VIEWS[0], key="view", on_change=_on_view,
                                        label_visibility="collapsed") or VIEWS[0]
    with cs:
        choice = st.segmented_control("Scenario", SCENARIOS, default=SCENARIOS[0], key="scenario",
                                      on_change=_on_scenario, label_visibility="collapsed") or SCENARIOS[0]
    executive = view == VIEWS[1]
    hdr.markdown(header_html("Executive view · Broadband operations" if executive else "Network operations console · Broadband"), unsafe_allow_html=True)
    if executive:
        st.markdown(EXEC_CSS, unsafe_allow_html=True)
    frames = FRAMES[choice]
    mins = [f["minute"] for f in frames]

    if executive:
        render_impact(choice, frames)
        return

    name, blurb = SCEN_INFO[choice[0]]
    st.markdown(f'<div class="scen-t">{esc(name)}</div><div class="scen-d">{esc(blurb)}</div>', unsafe_allow_html=True)

    if ss.get("minute") not in mins:
        ss["minute"] = mins[0]
    c1, c2, c3, c4 = st.columns([1, 1.6, 1, 9], vertical_alignment="bottom")
    c1.button("◀ Back", on_click=_step, args=(-1,), use_container_width=True)
    if ss.get("playing"):
        c2.button("⏸ Pause", on_click=_pause, use_container_width=True)
    else:
        c2.button("▶ Play replay", on_click=_play, type="primary", use_container_width=True)
    c3.button("Next ▶", on_click=_step, args=(1,), use_container_width=True)
    minute = c4.select_slider("Minutes since the first sign of trouble", options=mins, key="minute",
                              format_func=lambda m: f"minute {m}")

    ev = next(f for f in frames if f["minute"] == minute)
    tier, reasons = score(ev)
    pool = TICKET_POOL[choice[0]]
    tickets = random.Random(minute).sample(pool, min(4, len(pool))) if ev["tickets_last_15min"] else []

    render_console(choice, frames, ev, tier, reasons, tickets, sim_fail, minute)

    if ss.get("playing"):
        i = mins.index(minute)
        if i < len(mins) - 1:
            time.sleep(1.8)
            ss["_goto"] = mins[i + 1]
            st.rerun()
        else:
            ss["playing"] = False


main()
