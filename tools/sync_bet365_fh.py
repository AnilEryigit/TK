"""Standalone 24/7 Cloud Bet365 1st-Half (İlk Yarı) Scanner with Persistent Opening Memory.

Runs on GitHub Actions every 2 hours (even when the user's PC is off), scans
Today (0), Tomorrow (+1), +2 Days (+2), and Yesterday (-1), persists every
match's earliest seen Bet365 1st-half opening & intermediate ticks in
data/odds_history_memory.json, tags iddaa.com VAR/YOK availability, and writes
data/live_bet365_fh.json for Cloudflare Pages (www.tkanlysis.gleeze.com).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import time
import urllib.request

TZ_TR = timezone(timedelta(hours=3))
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

LIVE_CACHE_PATH = DATA_DIR / "live_bet365_fh.json"
ODDS_MEMORY_PATH = DATA_DIR / "odds_history_memory.json"

MAGIC_ODDS = [3.10, 4.00, 4.75, 5.50, 6.50, 9.00]
MAGIC_SET = {round(x, 2) for x in MAGIC_ODDS}

IDDAA_EVENTS_URL = "https://sportsbookv2.iddaa.com/sportsbook/events?st=1&type=0&version=0"
_TR_TRANS = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_STOP_WORDS = {
    "fc", "fk", "sk", "sc", "ac", "cf", "cd", "ud", "sd", "rc", "as", "ss", "us",
    "bk", "if", "ik", "sv", "tsg", "vfb", "vfl", "rb", "club", "kulubu", "spor",
    "de", "la", "el", "al", "united", "utd", "city", "real", "atletico", "sporting",
    "inter", "athletic",
}

FS_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "X-Fsign": "SW9D1eZo",
}

GQL_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Origin": "https://www.flashscore.com",
    "Referer": "https://www.flashscore.com/",
}


def _round2(val) -> float | None:
    try:
        v = float(val)
        return round(v, 2) if v > 1.0 else None
    except Exception:
        return None


def _norm_team(name: str) -> str:
    s = (name or "").translate(_TR_TRANS).lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _team_tokens(name: str) -> set[str]:
    all_t = [t for t in _norm_team(name).split() if len(t) >= 2]
    filt = [t for t in all_t if t not in _STOP_WORDS]
    return set(filt or all_t)


def _teams_match(a: str, b: str) -> bool:
    na, nb = _norm_team(a), _norm_team(b)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    ta, tb = _team_tokens(a), _team_tokens(b)
    if not ta or not tb:
        return False
    if ta & tb:
        return True
    return any(
        len(x) >= 4 and any(y.startswith(x[:4]) or x.startswith(y[:4]) for y in tb if len(y) >= 4)
        for x in ta
    )


def fetch_iddaa_index() -> list[dict]:
    try:
        req = urllib.request.Request(IDDAA_EVENTS_URL, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=14) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out = []
        for ev in (data.get("data") or {}).get("events", []):
            if ev.get("sid") != 1:
                continue
            iyms = None
            for m in ev.get("m") or []:
                omap = {x.get("n"): x.get("odd") for x in (m.get("o") or [])}
                if "1/2" in omap and "2/1" in omap:
                    try:
                        iyms = {"2/1": round(float(omap["2/1"]), 2), "1/2": round(float(omap["1/2"]), 2)}
                    except Exception:
                        pass
            out.append({
                "id": ev.get("i"),
                "ts": int(ev.get("d") or 0),
                "home": ev.get("hn") or "",
                "away": ev.get("an") or "",
                "iyms": iyms,
            })
        return out
    except Exception:
        return []


def tag_iddaa(matches: list[dict], iddaa_events: list[dict]) -> int:
    matched = 0
    for m in matches:
        mts = int(m.get("ts") or 0)
        mh, ma = m.get("home") or "", m.get("away") or ""
        hit = None
        for ev in iddaa_events:
            if mts and ev["ts"] and abs(mts - ev["ts"]) > 7200:
                continue
            if _teams_match(mh, ev["home"]) and _teams_match(ma, ev["away"]):
                hit = ev
                break
        m["iddaa_available"] = bool(hit)
        m["iddaa_id"] = hit["id"] if hit else None
        m["iddaa_iyms"] = hit["iyms"] if hit else None
        if hit:
            matched += 1
    return matched


def fetch_fs_day_matches(offset: int) -> list[dict]:
    url = f"https://local-global.flashscore.ninja/2/x/feed/f_1_{offset}_3_tr-tr_4"
    try:
        req = urllib.request.Request(url, headers=FS_HEADERS)
        with urllib.request.urlopen(req, timeout=14) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return []

    matches: list[dict] = []
    current_country, current_league = "", "Diğer Lig"
    for section in raw.split("~"):
        if section.startswith("ZA÷"):
            meta = {}
            for p in section.split("¬"):
                if "÷" in p:
                    k, v = p.split("÷", 1)
                    meta[k] = v
            full_lg = meta.get("ZA", "")
            if ": " in full_lg:
                current_country, current_league = full_lg.split(": ", 1)
            else:
                current_country, current_league = "", full_lg or "Diğer Lig"
        elif section.startswith("AA÷"):
            d = {}
            for p in section.split("¬"):
                if "÷" in p:
                    k, v = p.split("÷", 1)
                    d[k] = v
            eid = d.get("AA")
            if not eid:
                continue
            ts = int(d.get("AD") or 0)
            dt = datetime.fromtimestamp(ts, tz=TZ_TR) if ts else datetime.now(TZ_TR)
            ab = d.get("AB", "1")
            state = "FINISHED" if ab == "3" else ("LIVE" if ab == "2" else "UPCOMING")
            ag, ah = d.get("AG", ""), d.get("AH", "")
            bc, bd = d.get("BC", ""), d.get("BD", "")
            hg = int(ag) if ag.isdigit() else None
            ag_away = int(ah) if ah.isdigit() else None
            h_ht = a_ht = None
            if hg is not None and ag_away is not None and bc.isdigit() and bd.isdigit():
                h2, a2 = int(bc), int(bd)
                if hg >= h2 and ag_away >= a2:
                    h_ht, a_ht = hg - h2, ag_away - a2
            ht_ft = None
            is_rev = False
            if state == "FINISHED" and None not in (hg, ag_away, h_ht, a_ht):
                ht_r = "1" if h_ht > a_ht else ("2" if a_ht > h_ht else "X")
                ft_r = "1" if hg > ag_away else ("2" if ag_away > hg else "X")
                ht_ft = f"{ht_r}/{ft_r}"
                is_rev = ht_ft in ("1/2", "2/1")
            matches.append({
                "fs_id": eid,
                "home_pid": d.get("JA"),
                "away_pid": d.get("JB"),
                "ts": ts,
                "date": dt.strftime("%d.%m.%Y"),
                "short_date": dt.strftime("%d.%m"),
                "time": dt.strftime("%H:%M"),
                "day_offset": offset,
                "country": current_country,
                "league": current_league,
                "home": d.get("AE", ""),
                "away": d.get("AF", ""),
                "state": state,
                "live_minute": d.get("BA", "") if state == "LIVE" else "",
                "hg": hg,
                "ag": ag_away,
                "h_ht": h_ht,
                "a_ht": a_ht,
                "score": f"{hg}-{ag_away}" if hg is not None and ag_away is not None else None,
                "ht_score": f"{h_ht}-{a_ht}" if h_ht is not None and a_ht is not None else None,
                "ht_ft": ht_ft,
                "is_reversal": is_rev,
            })
    return matches


def _extract_1x2(odds_list: list[dict], scope: str, bm_ids: tuple[int, ...], home_pid: str | None, away_pid: str | None) -> dict | None:
    cands = [o for o in (odds_list or []) if o.get("bettingScope") == scope and o.get("bettingType") == "HOME_DRAW_AWAY"]
    chosen = None
    for bm in bm_ids:
        chosen = next((o for o in cands if o.get("bookmakerId") == bm), None)
        if chosen:
            break
    if not chosen:
        return None
    items = chosen.get("odds") or []
    if len(items) != 3:
        return None
    draw = next((x for x in items if x.get("eventParticipantId") is None), items[2])
    non_draw = [x for x in items if x is not draw]
    if len(non_draw) != 2:
        return None
    h = next((x for x in non_draw if home_pid and x.get("eventParticipantId") == home_pid), None)
    a = next((x for x in non_draw if away_pid and x.get("eventParticipantId") == away_pid), None)
    if not h or not a or h is a:
        h, a = non_draw[0], non_draw[1]
    o_vals = [_round2(h.get("opening") or h.get("value")), _round2(draw.get("opening") or draw.get("value")), _round2(a.get("opening") or a.get("value"))]
    c_vals = [_round2(h.get("value")), _round2(draw.get("value")), _round2(a.get("value"))]
    if any(v is None for v in o_vals) or any(v is None for v in c_vals):
        return None
    return {"open": o_vals, "close": c_vals, "bookmaker_id": chosen.get("bookmakerId")}


def _extract_uk_early_open_consensus(odds_list: list[dict], b365_open: list[float], home_pid: str | None, away_pid: str | None) -> list[dict]:
    cands = [o for o in (odds_list or []) if o.get("bettingScope") == "FIRST_HALF" and o.get("bettingType") == "HOME_DRAW_AWAY" and o.get("bookmakerId") not in (16, 419)]
    if len(cands) < 3:
        return []
    cols = ["1", "X", "2"]
    counts = [{} for _ in range(3)]
    for o in cands:
        items = o.get("odds") or []
        if len(items) != 3:
            continue
        draw = next((x for x in items if x.get("eventParticipantId") is None), items[2])
        non_draw = [x for x in items if x is not draw]
        if len(non_draw) != 2:
            continue
        h = next((x for x in non_draw if home_pid and x.get("eventParticipantId") == home_pid), None)
        a = next((x for x in non_draw if away_pid and x.get("eventParticipantId") == away_pid), None)
        if not h or not a or h is a:
            h, a = non_draw[0], non_draw[1]
        vals = [_round2(h.get("opening") or h.get("value")), _round2(draw.get("opening") or draw.get("value")), _round2(a.get("opening") or a.get("value"))]
        for i, v in enumerate(vals):
            if v is not None and v in MAGIC_SET:
                counts[i][v] = counts[i].get(v, 0) + 1
    out = []
    for i in range(3):
        b_ov = b365_open[i]
        for mv, cnt in counts[i].items():
            if cnt >= 3 and mv != b_ov and abs(mv - b_ov) / mv <= 0.12:
                out.append({"col": cols[i], "odd": mv, "bm_count": cnt})
    return out


def fetch_bet365_odds(eid: str, home_pid: str | None, away_pid: str | None) -> dict:
    out: dict = {}
    for geo, sub, bm_ids in (("GB", "GBENG", (16,)), ("IT", "ITRM", (419,))):
        if "fh" in out and "ft" in out:
            break
        url = f"https://global.ds.lsapp.eu/odds/pq_graphql?_hash=oce&eventId={eid}&projectId=2&geoIpCode={geo}&geoIpSubdivisionCode={sub}"
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=GQL_HEADERS)
                with urllib.request.urlopen(req, timeout=7) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                odds_list = ((data.get("data") or {}).get("findOddsByEventId") or {}).get("odds", [])
                if not odds_list:
                    break
                if "fh" not in out:
                    fh = _extract_1x2(odds_list, "FIRST_HALF", bm_ids, home_pid, away_pid)
                    if fh:
                        if geo == "GB":
                            fh["early_consensus"] = _extract_uk_early_open_consensus(odds_list, fh["open"], home_pid, away_pid)
                        out["fh"] = fh
                if "ft" not in out:
                    ft = _extract_1x2(odds_list, "FULL_TIME", bm_ids, home_pid, away_pid)
                    if ft:
                        out["ft"] = ft
                break
            except Exception:
                if attempt == 0:
                    time.sleep(0.15)
    return out


def _load_memory() -> dict:
    if not ODDS_MEMORY_PATH.exists():
        return {}
    try:
        return json.loads(ODDS_MEMORY_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_memory(mem: dict) -> None:
    if len(mem) > 3500:
        keys = sorted(mem.keys(), key=lambda k: mem[k].get("last_ts", 0))[-3500:]
        mem = {k: mem[k] for k in keys}
    ODDS_MEMORY_PATH.write_text(json.dumps(mem, ensure_ascii=False), encoding="utf-8")


def _merge_memory(fs_id: str, fh: dict, mem: dict, now_ts: int) -> dict:
    entry = mem.get(fs_id)
    o, c = fh["open"], fh["close"]
    if not entry:
        seen = [sorted({o[i], c[i]}) for i in range(3)]
        mem[fs_id] = {"first_open": list(o), "seen": seen, "first_ts": now_ts, "last_ts": now_ts}
        fh["seen"] = seen
        return fh
    seen = entry.get("seen") or [[], [], []]
    for i in range(3):
        s = set(seen[i])
        s.add(o[i])
        s.add(c[i])
        seen[i] = sorted(s)
    entry["seen"] = seen
    entry["last_ts"] = now_ts
    if entry.get("first_open") and len(entry["first_open"]) == 3:
        fh["open"] = list(entry["first_open"])
    fh["seen"] = seen
    return fh


def analyze_fh_signal(fh: dict) -> dict:
    cols = ["1", "X", "2"]
    o, c = fh["open"], fh["close"]
    seen_all = fh.get("seen") or [[o[i], c[i]] for i in range(3)]
    hits = []
    for i, col in enumerate(cols):
        ov, cv = round(float(o[i]), 2), round(float(c[i]), 2)
        in_o, in_c = ov in MAGIC_SET, cv in MAGIC_SET
        hist_hits = [round(float(v), 2) for v in seen_all[i] if round(float(v), 2) in MAGIC_SET]
        if in_o or in_c or hist_hits:
            if in_o and in_c:
                phase, val = "Açılış & Maç Öncesi", cv
            elif in_c:
                phase, val = "Maç Öncesi (Kapanış)", cv
            elif in_o:
                phase, val = "Açılış", ov
            else:
                phase, val = "Ara Hareket (Geçmiş Tik)", hist_hits[0]
            hits.append({
                "col": col, "odd": val, "open_odd": ov, "close_odd": cv,
                "in_open": in_o, "in_close": in_c, "early_consensus": False,
                "phase": phase, "moved_into": in_c and not in_o,
            })
    existing = {h["col"] for h in hits}
    for ec in fh.get("early_consensus") or []:
        ev_odd = round(float(ec["odd"]), 2)
        if ev_odd in MAGIC_SET and ec["col"] not in existing:
            idx = cols.index(ec["col"])
            hits.append({
                "col": ec["col"], "odd": ev_odd, "open_odd": o[idx], "close_odd": c[idx],
                "in_open": True, "in_close": False, "early_consensus": True,
                "phase": f"Erken Açılış ({ec['bm_count']} UK büro)", "moved_into": False,
            })
    if not hits:
        return {"has_signal": False, "hits": [], "pick": None, "strength": 0, "summary": ""}
    hit_cols = {h["col"] for h in hits}
    home_fav, away_fav = c[0] < c[2], c[2] < c[0]
    if "2" in hit_cols and "1" not in hit_cols:
        pick = "2/1"
    elif "1" in hit_cols and "2" not in hit_cols:
        pick = "1/2"
    elif "1" in hit_cols and "2" in hit_cols:
        pick = "1/2 & 2/1"
    else:
        pick = "2/1" if home_fav else ("1/2" if away_fav else "1/2 & 2/1")
    strength = 65
    if any(h["in_close"] for h in hits):
        strength += 12
    if any(h["moved_into"] for h in hits):
        strength += 10
    if len(hits) >= 2:
        strength += 8
    if ("2" in hit_cols and home_fav) or ("1" in hit_cols and away_fav):
        strength += 5
    return {
        "has_signal": True,
        "hits": hits,
        "pick": pick,
        "strength": min(99, strength),
        "summary": " • ".join(f"İY {h['col']}: {h['odd']:.2f} ({h['phase']})" for h in hits),
    }


def main() -> None:
    now = datetime.now(TZ_TR)
    now_ts = int(now.timestamp())
    all_matches: list[dict] = []
    seen_ids: set[str] = set()
    # Scan Today (0), Tomorrow (+1), +2 Days (+2) for earliest opening capture, plus Yesterday (-1) for finished checks
    for offset in (0, 1, 2, -1):
        for m in fetch_fs_day_matches(offset):
            if m["fs_id"] not in seen_ids:
                seen_ids.add(m["fs_id"])
                all_matches.append(m)

    iddaa_events = fetch_iddaa_index()
    tag_iddaa(all_matches, iddaa_events)

    upcoming = [m for m in all_matches if m["state"] in ("UPCOMING", "LIVE") and m["day_offset"] in (0, 1, 2)]
    finished = [m for m in all_matches if m["state"] == "FINISHED" and m["day_offset"] in (0, -1)]
    upcoming.sort(key=lambda x: (0 if x.get("iddaa_available") else 1, x["ts"]))
    finished.sort(key=lambda x: (0 if x.get("iddaa_available") else 1, -x["ts"]))

    pool = upcoming[:1100] + finished[:150]
    print(f"[Cloud Sync] Pool={len(pool)} (upcoming={len(upcoming)}, iddaa_events={len(iddaa_events)})", flush=True)

    def _work(m: dict) -> dict | None:
        od = fetch_bet365_odds(m["fs_id"], m.get("home_pid"), m.get("away_pid"))
        if "fh" not in od:
            return None
        mc = dict(m)
        mc["b365_fh"] = od["fh"]
        mc["b365_ft"] = od.get("ft")
        return mc

    mem = _load_memory()
    enriched: list[dict] = []
    with ThreadPoolExecutor(max_workers=32) as ex:
        for res in ex.map(_work, pool):
            if res is not None:
                res["b365_fh"] = _merge_memory(res["fs_id"], res["b365_fh"], mem, now_ts)
                res["signal"] = analyze_fh_signal(res["b365_fh"])
                enriched.append(res)

    _save_memory(mem)
    enriched.sort(key=lambda x: (0 if x["state"] == "LIVE" else (1 if x["state"] == "UPCOMING" else 2), x["ts"]))
    payload = {
        "updated_at": now.strftime("%d.%m.%Y %H:%M:%S"),
        "updated_ts": now_ts,
        "source": "24/7 GitHub Actions Cloud Sync + Persistent Opening Memory",
        "magic_odds": MAGIC_ODDS,
        "total_scanned": len(pool),
        "with_bet365_fh": len(enriched),
        "iddaa_matched": sum(1 for m in enriched if m.get("iddaa_available")),
        "signal_count": sum(1 for m in enriched if m["signal"]["has_signal"]),
        "memory_size": len(mem),
        "matches": enriched,
    }
    LIVE_CACHE_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(
        f"[Cloud Sync] DONE! Bet365 FH={payload['with_bet365_fh']} | Signals={payload['signal_count']} | "
        f"iddaa.com VAR={payload['iddaa_matched']} | Memory={len(mem)} matches",
        flush=True,
    )


if __name__ == "__main__":
    main()
