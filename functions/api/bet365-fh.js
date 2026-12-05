// Cloudflare Pages Function: /api/bet365-fh
// Live Bet365 FIRST_HALF & FULL_TIME 1X2 odds scanner via FlashScore Edge

const FS_HEADERS = {
  "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
  "X-Fsign": "SW9D1eZo",
};

const GQL_HEADERS = {
  "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
  "Origin": "https://www.flashscore.com",
  "Referer": "https://www.flashscore.com/",
};

function round2(v) {
  const n = Number(v);
  return Number.isFinite(n) && n > 1.0 ? Math.round(n * 100) / 100 : null;
}

function parseFSFeed(raw, offset) {
  const matches = [];
  let currentCountry = "";
  let currentLeague = "Diğer Lig";
  for (const section of raw.split("~")) {
    if (section.startsWith("ZA÷")) {
      const meta = {};
      for (const p of section.split("¬")) {
        const idx = p.indexOf("÷");
        if (idx > 0) meta[p.slice(0, idx)] = p.slice(idx + 1);
      }
      const fullLg = meta.ZA || "";
      if (fullLg.includes(": ")) {
        const [c, ...rest] = fullLg.split(": ");
        currentCountry = c;
        currentLeague = rest.join(": ");
      } else {
        currentCountry = "";
        currentLeague = fullLg || "Diğer Lig";
      }
    } else if (section.startsWith("AA÷")) {
      const d = {};
      for (const p of section.split("¬")) {
        const idx = p.indexOf("÷");
        if (idx > 0) d[p.slice(0, idx)] = p.slice(idx + 1);
      }
      if (!d.AA) continue;
      const ts = parseInt(d.AD || "0", 10);
      const dt = new Date((ts + 3 * 3600) * 1000);
      const pad = n => String(n).padStart(2, "0");
      const shortDate = `${pad(dt.getUTCDate())}.${pad(dt.getUTCMonth() + 1)}`;
      const timeStr = `${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())}`;
      const ab = d.AB || "1";
      const state = ab === "3" ? "FINISHED" : ab === "2" ? "LIVE" : "UPCOMING";
      const hg = /^\d+$/.test(d.AG || "") ? parseInt(d.AG, 10) : null;
      const ag = /^\d+$/.test(d.AH || "") ? parseInt(d.AH, 10) : null;
      let h_ht = null, a_ht = null;
      if (hg !== null && ag !== null && /^\d+$/.test(d.BC || "") && /^\d+$/.test(d.BD || "")) {
        const h2 = parseInt(d.BC, 10), a2 = parseInt(d.BD, 10);
        if (hg >= h2 && ag >= a2) { h_ht = hg - h2; a_ht = ag - a2; }
      }
      matches.push({
        fs_id: d.AA,
        home_pid: d.JA || null,
        away_pid: d.JB || null,
        ts,
        short_date: shortDate,
        time: timeStr,
        day_offset: offset,
        country: currentCountry,
        league: currentLeague,
        home: d.AE || "",
        away: d.AF || "",
        state,
        live_minute: state === "LIVE" ? (d.BA || "") : "",
        score: hg !== null && ag !== null ? `${hg}-${ag}` : null,
        ht_score: h_ht !== null && a_ht !== null ? `${h_ht}-${a_ht}` : null,
      });
    }
  }
  return matches;
}

function extract1x2(oddsList, scope, homePid, awayPid) {
  const cands = (oddsList || []).filter(o => o.bettingScope === scope && o.bettingType === "HOME_DRAW_AWAY");
  const chosen = cands.find(o => o.bookmakerId === 16) || cands.find(o => o.bookmakerId === 419);
  if (!chosen || !Array.isArray(chosen.odds) || chosen.odds.length !== 3) return null;
  const items = chosen.odds;
  const draw = items.find(x => x.eventParticipantId == null) || items[2];
  const nonDraw = items.filter(x => x !== draw);
  if (nonDraw.length !== 2) return null;
  let h = nonDraw.find(x => homePid && x.eventParticipantId === homePid);
  let a = nonDraw.find(x => awayPid && x.eventParticipantId === awayPid);
  if (!h || !a || h === a) { [h, a] = nonDraw; }
  const open = [round2(h.opening || h.value), round2(draw.opening || draw.value), round2(a.opening || a.value)];
  const close = [round2(h.value), round2(draw.value), round2(a.value)];
  if (open.some(v => v === null) || close.some(v => v === null)) return null;
  return { open, close, bookmaker_id: chosen.bookmakerId };
}

const STOP_WORDS = new Set(["fc","fk","sk","sc","ac","cf","cd","ud","sd","rc","as","ss","us","bk","if","ik","sv","tsg","vfb","vfl","rb","club","kulubu","spor","de","la","el","al","united","utd","city","real","atletico","sporting","inter","athletic"]);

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

async function fetchIddaaEvents() {
  try {
    const r = await fetch("https://sportsbookv2.iddaa.com/sportsbook/events?st=1&type=0&version=0", {
      headers: { "User-Agent": "Mozilla/5.0", "Accept": "application/json" },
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
    const offset = parseInt(url.searchParams.get("offset") || "0", 10);
    const page = Math.max(0, parseInt(url.searchParams.get("page") || "0", 10));
    const pageSize = 35; // Stay safely within CF Workers 50-subrequest limit

    const feedUrl = `https://local-global.flashscore.ninja/2/x/feed/f_1_${offset}_3_tr-tr_4`;
    const [feedRes, iddaaEvents] = await Promise.all([
      fetch(feedUrl, { headers: FS_HEADERS }),
      fetchIddaaEvents(),
    ]);
    if (!feedRes.ok) {
      return new Response(JSON.stringify({ ok: false, error: `Feed HTTP ${feedRes.status}` }), {
        status: 502,
        headers: { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*" },
      });
    }
    const raw = await feedRes.text();
    const all = parseFSFeed(raw, offset);
    const upcoming = all.filter(m => m.state === "UPCOMING" || m.state === "LIVE").sort((a, b) => a.ts - b.ts);
    const slice = upcoming.slice(page * pageSize, (page + 1) * pageSize);

    const results = await Promise.all(
      slice.map(async m => {
        try {
          const gqlUrl = `https://global.ds.lsapp.eu/odds/pq_graphql?_hash=oce&eventId=${m.fs_id}&projectId=2&geoIpCode=GB&geoIpSubdivisionCode=GBENG`;
          const r = await fetch(gqlUrl, { headers: GQL_HEADERS });
          if (!r.ok) return null;
          const data = await r.json();
          const oddsList = data?.data?.findOddsByEventId?.odds || [];
          const fh = extract1x2(oddsList, "FIRST_HALF", m.home_pid, m.away_pid);
          if (!fh) return null;
          const ft = extract1x2(oddsList, "FULL_TIME", m.home_pid, m.away_pid);
          const iddaaHit = iddaaEvents.find(ev => (!m.ts || !ev.ts || Math.abs(m.ts - ev.ts) <= 7200) && teamsMatch(m.home, ev.home) && teamsMatch(m.away, ev.away));
          return {
            ...m,
            b365_fh: fh,
            b365_ft: ft,
            iddaa_available: Boolean(iddaaHit),
            iddaa_id: iddaaHit ? iddaaHit.id : null,
            iddaa_iyms: iddaaHit ? iddaaHit.iyms : null,
          };
        } catch {
          return null;
        }
      })
    );

    const enriched = results.filter(Boolean);
    const nowTR = new Date(Date.now() + 3 * 3600 * 1000);
    const pad = n => String(n).padStart(2, "0");
    const updatedAt = `${pad(nowTR.getUTCDate())}.${pad(nowTR.getUTCMonth() + 1)}.${nowTR.getUTCFullYear()} ${pad(nowTR.getUTCHours())}:${pad(nowTR.getUTCMinutes())}`;

    return new Response(JSON.stringify({
      ok: true,
      updated_at: updatedAt,
      offset,
      page,
      total_upcoming: upcoming.length,
      has_more: (page + 1) * pageSize < upcoming.length,
      matches: enriched,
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
