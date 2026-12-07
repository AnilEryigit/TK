"""Standalone 24/7 Cloud Bet365 1st-Half Scanner powered by live.nowgoal.life (Bet365 cid=8).

Runs on GitHub Actions every 2 hours (even when PC is off), fetches today's live/upcoming
matches + yesterday's finished matches from live.nowgoal.life, pulls exact AiScore-identical
Bet365 1st-Half (h=1) & Full-Time (h=0) Initial & Live 1X2 odds, tags iddaa.com VAR/YOK,
persists odds history memory, and updates data/live_bet365_fh.json for www.tkanlysis.gleeze.com.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import http.cookiejar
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

NOWGOAL_BASE = "https://live.nowgoal.life"
CHROME_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

IDDAA_EVENTS_URL = "https://sportsbookv2.iddaa.com/sportsbook/events?st=1&type=0&version=0"
_TR_TRANS = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_STOP_WORDS = {
    "fc", "fk", "sk", "sc", "ac", "cf", "cd", "ud", "sd", "rc", "as", "ss", "us",
    "bk", "if", "ik", "sv", "tsg", "vfb", "vfl", "rb", "club", "kulubu", "spor",
    "de", "la", "el", "al", "united", "utd", "city", "real", "atletico", "sporting",
    "inter", "athletic", "afc", "youth",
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
        req = urllib.request.Request(IDDAA_EVENTS_URL, headers={"User-Agent": CHROME_UA, "Accept": "application/json"})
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


def _split_js_array(inner: str) -> list[str]:
    out, buf, in_q = [], [], False
    i, n = 0, len(inner)
    while i < n:
        ch = inner[i]
        if ch == "'" and (i == 0 or inner[i - 1] != "\\"):
            in_q = not in_q
        elif ch == "," and not in_q:
            out.append("".join(buf).strip().strip("'"))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    out.append("".join(buf).strip().strip("'"))
    return out


def _parse_nowgoal_js(raw: str, day_offset: int) -> list[dict]:
    leagues: dict[int, str] = {}
    for m in re.finditer(r"B\[(\d+)\]=\[([^\]]+)\]", raw):
        parts = _split_js_array(m.group(2))
        if len(parts) >= 3:
            leagues[int(m.group(1))] = parts[2] or parts[1] or "Diğer Lig"

    matches: list[dict] = []
    for m in re.finditer(r"A\[(\d+)\]=\[([^\]]+)\]", raw):
        parts = _split_js_array(m.group(2))
        if len(parts) < 13 or not parts[0].isdigit():
            continue
        sid = parts[0]
        lg_idx = int(parts[1]) if parts[1].isdigit() else 0
        try:
            dt_tr = datetime.strptime(parts[6], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone(TZ_TR)
            ts = int(dt_tr.timestamp())
        except Exception:
            dt_tr = datetime.now(TZ_TR)
            ts = int(dt_tr.timestamp())

        raw_st = int(parts[8]) if re.match(r"^-?\d+$", parts[8]) else 0
        state = "FINISHED" if raw_st == -1 else ("LIVE" if raw_st in (1, 2, 3, 4) else "UPCOMING")
        hg = int(parts[9]) if parts[9].isdigit() else None
        ag = int(parts[10]) if parts[10].isdigit() else None
        h_ht = int(parts[11]) if parts[11].isdigit() else None
        a_ht = int(parts[12]) if parts[12].isdigit() else None
        ht_ft = None
        is_rev = False
        if state == "FINISHED" and None not in (hg, ag, h_ht, a_ht):
            ht_r = "1" if h_ht > a_ht else ("2" if a_ht > h_ht else "X")
            ft_r = "1" if hg > ag else ("2" if ag > hg else "X")
            ht_ft = f"{ht_r}/{ft_r}"
            is_rev = ht_ft in ("1/2", "2/1")

        matches.append({
            "fs_id": f"ng_{sid}",
            "ng_id": sid,
            "ng_state": raw_st,
            "ts": ts,
            "date": dt_tr.strftime("%d.%m.%Y"),
            "short_date": dt_tr.strftime("%d.%m"),
            "time": dt_tr.strftime("%H:%M"),
            "day_offset": day_offset,
            "country": "",
            "league": leagues.get(lg_idx, "Diğer Lig"),
            "home": parts[4],
            "away": parts[5],
            "state": state,
            "live_minute": "CANLI" if state == "LIVE" else "",
            "hg": hg,
            "ag": ag,
            "h_ht": h_ht,
            "a_ht": a_ht,
            "score": f"{hg}-{ag}" if state != "UPCOMING" and hg is not None and ag is not None else None,
            "ht_score": f"{h_ht}-{a_ht}" if state != "UPCOMING" and h_ht is not None and a_ht is not None else None,
            "ht_ft": ht_ft,
            "is_reversal": is_rev,
        })
    return matches


def fetch_nowgoal_schedule() -> list[dict]:
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [("User-Agent", CHROME_UA), ("Referer", f"{NOWGOAL_BASE}/")]
    try:
        op.open(f"{NOWGOAL_BASE}/", timeout=8).read(500)
    except Exception:
        pass
    all_m, seen = [], set()
    for path, offset in [("/gf/data/bf_en-idn1.js", 0), ("/gf/data/finish/bf_en-idn1.js", -1)]:
        try:
            raw = op.open(f"{NOWGOAL_BASE}{path}", timeout=12).read().decode("utf-8", errors="ignore")
            if "var A=" not in raw and path == "/gf/data/bf_en-idn1.js":
                raw = op.open(f"{NOWGOAL_BASE}/gf/data/bf_en-idn.js", timeout=12).read().decode("utf-8", errors="ignore")
            if "var A=" in raw:
                for m in _parse_nowgoal_js(raw, offset):
                    if m["ng_id"] not in seen:
                        seen.add(m["ng_id"])
                        all_m.append(m)
        except Exception:
            continue
    return all_m


def fetch_nowgoal_bet365_odds(sid: str, ng_state: int = 0) -> dict:
    headers = {"User-Agent": CHROME_UA, "Referer": f"{NOWGOAL_BASE}/oddscomp/{sid}"}
    out: dict = {}
    for h_flag, key in ((1, "fh"), (0, "ft")):
        url = f"{NOWGOAL_BASE}/ajax/soccerajax?type=14&t=1&id={sid}&h={h_flag}&s={ng_state}"
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                mix = (data.get("Data") or {}).get("mixodds") or []
                b365 = next((x for x in mix if str(x.get("cid")) == "8"), None)
                if b365:
                    euro = b365.get("euro") or {}
                    f_obj, l_obj = euro.get("f") or {}, euro.get("l") or {}
                    o_vals = [_round2(f_obj.get("u")), _round2(f_obj.get("g")), _round2(f_obj.get("d"))]
                    c_vals = [_round2(l_obj.get("u")), _round2(l_obj.get("g")), _round2(l_obj.get("d"))]
                    if all(v is not None for v in o_vals) and all(v is not None for v in c_vals):
                        out[key] = {"open": o_vals, "close": c_vals, "bookmaker_id": 8, "source": "NowGoal Bet365"}
                break
            except Exception:
                if attempt == 0:
                    time.sleep(0.15)
        if key == "fh" and "fh" not in out:
            break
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
    all_matches = fetch_nowgoal_schedule()
    iddaa_events = fetch_iddaa_index()
    tag_iddaa(all_matches, iddaa_events)

    upcoming = [m for m in all_matches if m["state"] in ("UPCOMING", "LIVE")]
    finished = [m for m in all_matches if m["state"] == "FINISHED"]
    upcoming.sort(key=lambda x: (0 if x.get("iddaa_available") else 1, x["ts"]))
    finished.sort(key=lambda x: (0 if x.get("iddaa_available") else 1, -x["ts"]))

    pool = upcoming[:400] + finished[:220]
    print(f"[NowGoal Cloud Sync] Pool={len(pool)} (upcoming={len(upcoming)}, finished={len(finished)}, iddaa={len(iddaa_events)})", flush=True)

    def _work(m: dict) -> dict | None:
        od = fetch_nowgoal_bet365_odds(m["ng_id"], m.get("ng_state", 0))
        if "fh" not in od:
            return None
        mc = dict(m)
        mc["b365_fh"] = od["fh"]
        mc["b365_ft"] = od.get("ft")
        return mc

    mem = _load_memory()
    enriched: list[dict] = []
    with ThreadPoolExecutor(max_workers=24) as ex:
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
        "source": "live.nowgoal.life (Bet365 cid=8 • %100 Gerçek İlk Açılış & Kapanış)",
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
        f"[NowGoal Cloud Sync] DONE! Bet365 FH={payload['with_bet365_fh']} | Signals={payload['signal_count']} | "
        f"iddaa.com VAR={payload['iddaa_matched']} | Memory={len(mem)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
