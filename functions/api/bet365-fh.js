// Cloudflare Pages Function: /api/bet365-fh
// Live Bet365 (cid=8) FIRST_HALF & FULL_TIME 1X2 odds scanner via live.nowgoal.life

const NOWGOAL_BASE = "https://live.nowgoal.life";
const CHROME_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36";
const STOP_WORDS = new Set(["fc","fk","sk","sc","ac","cf","cd","ud","sd","rc","as","ss","us","bk","if","ik","sv","tsg","vfb","vfl","rb","club","kulubu","spor","de","la","el","al","united","utd","city","real","atletico","sporting","inter","athletic","afc","youth"]);

function round2(v) {
  const n = Number(v);
  return Number.isFinite(n) && n > 1.0 ? Math.round(n * 100) / 100 : null;
}

function normTeam(s) {
  return String(s || "")
    .replace(/[çÇ]/g, "c").replace(/[ğĞ]/g, "g").replace(/[ıİ]/g, "i")
    .replace(/[öÖ]/g, "o").replace(/[şŞ]/g, "s").replace(/[üÜ]/g, "u")
    .toLowerCase().replace(/\([^)]*\)/g, " ").replace(/[^a-z0-9]+/g, " ").trim();
}

function teamTokens(s) {
  const all = normTeam(s).split(/\s+/).filter(t => t.length >= 2);
  const filt = all.filter(t => !STOP_WORDS.has(t));
  return filt.length ? filt : all;
}

function teamsMatch(a, b) {
  const na = normTeam(a), nb = normTeam(b);
  if (!na || !nb) return false;
  if (na === nb || na.includes(nb) || nb.includes(na)) return true;
  const ta = teamTokens(a), tb = teamTokens(b);
  const tbSet = new Set(tb);
  if (ta.some(x => tbSet.has(x))) return true;
  return ta.some(x => x.length >= 4 && tb.some(y => y.length >= 4 && (y.startsWith(x.slice(0, 4)) || x.startsWith(y.slice(0, 4)))));
}

function splitJsArray(inner) {
  const out = [];
  let buf = "", inQ = false;
  for (let i = 0; i < inner.length; i++) {
    const ch = inner[i];
    if (ch === "'" && (i === 0 || inner[i - 1] !== "\\")) {
      inQ = !inQ;
    } else if (ch === "," && !inQ) {
      out.push(buf.trim().replace(/^'|'$/g, ""));
      buf = "";
      continue;
    }
    buf += ch;
  }
  out.push(buf.trim().replace(/^'|'$/g, ""));
  return out;
}

function parseNowGoalJS(raw) {
  const leagues = new Map();
  for (const m of raw.matchAll(/B\[(\d+)\]=\[([^\]]+)\]/g)) {
    const parts = splitJsArray(m[2]);
    if (parts.length >= 3) leagues.set(Number(m[1]), parts[2] || parts[1] || "Diğer Lig");
  }
  const matches = [];
  const pad = n => String(n).padStart(2, "0");
  for (const m of raw.matchAll(/A\[(\d+)\]=\[([^\]]+)\]/g)) {
    const parts = splitJsArray(m[2]);
    if (parts.length < 13 || !/^\d+$/.test(parts[0])) continue;
    const sid = parts[0];
    const lgIdx = /^\d+$/.test(parts[1]) ? Number(parts[1]) : 0;
    const utcMs = Date.parse(parts[6].replace(" ", "T") + "Z");
    const ts = Number.isFinite(utcMs) ? Math.floor(utcMs / 1000) : Math.floor(Date.now() / 1000);
    const dt = new Date((ts + 3 * 3600) * 1000);
    const rawSt = /^-?\d+$/.test(parts[8]) ? Number(parts[8]) : 0;
    const state = rawSt === -1 ? "FINISHED" : ([1, 2, 3, 4].includes(rawSt) ? "LIVE" : "UPCOMING");
    const hg = /^\d+$/.test(parts[9]) ? Number(parts[9]) : null;
    const ag = /^\d+$/.test(parts[10]) ? Number(parts[10]) : null;
    const h_ht = /^\d+$/.test(parts[11]) ? Number(parts[11]) : null;
    const a_ht = /^\d+$/.test(parts[12]) ? Number(parts[12]) : null;
    matches.push({
      fs_id: `ng_${sid}`,
      ng_id: sid,
      ng_state: rawSt,
      ts,
      short_date: `${pad(dt.getUTCDate())}.${pad(dt.getUTCMonth() + 1)}`,
      time: `${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())}`,
      day_offset: 0,
      country: "",
      league: leagues.get(lgIdx) || "Diğer Lig",
      home: parts[4],
      away: parts[5],
      state,
      live_minute: state === "LIVE" ? "CANLI" : "",
      score: state !== "UPCOMING" && hg !== null && ag !== null ? `${hg}-${ag}` : null,
      ht_score: state !== "UPCOMING" && h_ht !== null && a_ht !== null ? `${h_ht}-${a_ht}` : null,
    });
  }
  return matches;
}

async function fetchIddaaEvents() {
  try {
    const r = await fetch("https://sportsbookv2.iddaa.com/sportsbook/events?st=1&type=0&version=0", {
      headers: { "User-Agent": CHROME_UA, "Accept": "application/json" },
    });
    if (!r.ok) return [];
    const j = await r.json();
    const out = [];
    for (const ev of j?.data?.events || []) {
      if (ev.sid !== 1) continue;
      let iyms = null;
      for (const m of ev.m || []) {
        const omap = {};
        for (const x of m.o || []) omap[x.n] = Number(x.odd);
        if (omap["1/2"] && omap["2/1"]) iyms = { "2/1": omap["2/1"], "1/2": omap["1/2"] };
      }
      out.push({ id: ev.i, ts: Number(ev.d || 0), home: ev.hn || "", away: ev.an || "", iyms });
    }
    return out;
  } catch {
    return [];
  }
}

export async function onRequestGet(context) {
  try {
    const url = new URL(context.request.url);
    const page = Math.max(0, parseInt(url.searchParams.get("page") || "0", 10));
    const pageSize = 32;

    const homeRes = await fetch(`${NOWGOAL_BASE}/`, { headers: { "User-Agent": CHROME_UA } });
    const setCookie = homeRes.headers.get("set-cookie") || "";
    const cookieHdr = setCookie.split(",").map(c => c.split(";")[0].trim()).filter(Boolean).join("; ");
    const ngHeaders = { "User-Agent": CHROME_UA, "Referer": `${NOWGOAL_BASE}/`, ...(cookieHdr ? { Cookie: cookieHdr } : {}) };

    const [feedRes, iddaaEvents] = await Promise.all([
      fetch(`${NOWGOAL_BASE}/gf/data/bf_en-idn1.js`, { headers: ngHeaders }),
      fetchIddaaEvents(),
    ]);
    let raw = await feedRes.text();
    if (!raw.includes("var A=")) {
      const fb = await fetch(`${NOWGOAL_BASE}/gf/data/bf_en-idn.js`, { headers: ngHeaders });
      raw = await fb.text();
    }

    const all = parseNowGoalJS(raw);
    const upcoming = all.filter(m => m.state === "UPCOMING" || m.state === "LIVE").sort((a, b) => a.ts - b.ts);
    const slice = upcoming.slice(page * pageSize, (page + 1) * pageSize);

    const results = await Promise.all(
      slice.map(async m => {
        try {
          const r = await fetch(`${NOWGOAL_BASE}/ajax/soccerajax?type=14&t=1&id=${m.ng_id}&h=1&s=${m.ng_state}`, {
            headers: { "User-Agent": CHROME_UA, "Referer": `${NOWGOAL_BASE}/oddscomp/${m.ng_id}` },
          });
          if (!r.ok) return null;
          const d = await r.json();
          const b365 = (d?.Data?.mixodds || []).find(x => String(x.cid) === "8");
          if (!b365?.euro) return null;
          const f = b365.euro.f || {}, l = b365.euro.l || {};
          const open = [round2(f.u), round2(f.g), round2(f.d)];
          const close = [round2(l.u), round2(l.g), round2(l.d)];
          if (open.some(v => v === null) || close.some(v => v === null)) return null;
          const iddaaHit = iddaaEvents.find(ev => (!m.ts || !ev.ts || Math.abs(m.ts - ev.ts) <= 7200) && teamsMatch(m.home, ev.home) && teamsMatch(m.away, ev.away));
          return {
            ...m,
            b365_fh: { open, close, bookmaker_id: 8, source: "NowGoal Bet365" },
            iddaa_available: Boolean(iddaaHit),
            iddaa_id: iddaaHit ? iddaaHit.id : null,
            iddaa_iyms: iddaaHit ? iddaaHit.iyms : null,
          };
        } catch {
          return null;
        }
      })
    );

    const nowTR = new Date(Date.now() + 3 * 3600 * 1000);
    const pad = n => String(n).padStart(2, "0");
    const updatedAt = `${pad(nowTR.getUTCDate())}.${pad(nowTR.getUTCMonth() + 1)}.${nowTR.getUTCFullYear()} ${pad(nowTR.getUTCHours())}:${pad(nowTR.getUTCMinutes())}`;

    return new Response(JSON.stringify({
      ok: true,
      source: "live.nowgoal.life (Bet365 cid=8)",
      updated_at: updatedAt,
      page,
      total_upcoming: upcoming.length,
      has_more: (page + 1) * pageSize < upcoming.length,
      matches: results.filter(Boolean),
    }), {
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Access-Control-Allow-Origin": "*",
        "Cache-Control": "public, max-age=180",
      },
    });
  } catch (err) {
    return new Response(JSON.stringify({ ok: false, error: String(err) }), {
      status: 500,
      headers: { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*" },
    });
  }
}
