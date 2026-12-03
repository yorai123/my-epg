"""Build my small EPG: primary source + extra sources that extend the days ahead.
Writes epg.xml.gz, report.txt and extra_channels.txt"""
import copy, difflib, gzip, json, os, re, shutil, sys, tempfile, time, urllib.parse, urllib.request, datetime as dt
import xml.etree.ElementTree as ET
from collections import defaultdict

PRIMARY = "https://epg.team/3.1.xml"
# sources used only to extend the days ahead (a source that fails is skipped and shown in report.txt)
EXTRAS = ["https://iptv-epg.org/files/epg-il.xml",
          "https://iptv-epg.org/files/epg-us.xml",
          "https://iptv-epg.org/files/epg-ca.xml",
          "http://iptv-content.rv77.pw/epg.xml.gz"]
OUT, REPORT, EXTRA_LIST = "epg.xml.gz", "report.txt", "extra_channels.txt"
KEEP_PAST_HOURS = 3
MAX_DAYS_AHEAD = 7
WANT_DAYS = 6.5        # channels that end earlier than this are listed as SHORT in report.txt
MERGE_GAP_SECONDS = 120

# YES channels: schedule only from the extra (Hebrew) sources; names used for matching
YES_DATA = "ch1148=IL: YES Movies Action HD;ch1149=IL: YES Movies Comedy HD;ch1150=IL: YES Movies Drama HD;ch1151=IL: YES Movies Kids HD;ch1158=IL: YES TV Action HD;ch1159=IL: YES TV Comedy HD;ch1160=IL: YES TV Drama HD;ch3030=IL: YES Plus Diamonds HD;ch1915=IL: YES Plus Cinema HD;ch4033=IL: YES Plus Love HD;ch4034=IL: YES Plus Dark HD;ch3174=IL: YES World Action HD;ch3175=IL: YES World Action 2 HD"
NAME_FALLBACK = dict(x.split("=") for x in YES_DATA.split(";"))
EXTRA_FIRST = set(NAME_FALLBACK)

# our channel name -> possible names in the extra sources (compared after normalising, word order ignored)
ALIAS_RAW = {
    "Sport 5": ["5sport"], "Sport 5 Plus": ["5plus"], "Sport 5 Live": ["5live"], "Sport 5 Gold": ["5gold"],
    "Sport 5 Stars": ["5stars"], "Sport 5 MAX": ["5max"], "Sport 5 4K": ["5sport 4k"],
    "Sport 1": ["ספורט 1"], "Sport 2": ["ספורט 2"], "Sport 3": ["ספורט 3"], "Sport 4": ["ספורט 4"],
    "Channel 12": ["קשת", "קשת 12", "ערוץ 12"], "Channel 13": ["רשת", "רשת 13", "ערוץ 13"],
    "Channel 11": ["כאן 11", "כאן"], "Channel 14": ["ערוץ 14"],
    "Channel 24": ["ערוץ החדשות 24", "חדשות 24"], "Kan Chinuchit 23": ["ערוץ חינוכית 23", "חינוכית 23"],
    "Humor Channel": ["ערוץ ההומור"], "Health Channel": ["ערוץ הבריאות"],
    "History": ["ערוץ ההיסטוריה"], "Travel Channel": ["ערוץ הטיולים"], "Food Channel": ["ערוץ האוכל"],
    "Good Life TV": ["החיים הטובים"], "Reality": ["ערוץ הריאליטי"], "Disney Channel": ["דיסני"],
    "Discovery Channel": ["דיסקברי"], "Nick": ["ניקלודיאון"], "Baby TV": ["בייבי"], "Hop": ["הופ!"],
    "Yam Tihoni": ["ים תיכוני"], "Yam Tihoni Plus": ["הערוץ הים תיכוני+"],
    "Turkish Drama Plus": ["ערוץ הדרמות הטורקיות+"], "Turkish Drama 2": ["2 ערוץ הדרמות הטורקיות"],
    "Turkish Drama 3": ["3 ערוץ הדרמות הטורקיות"], "Wiz": ["ערוץ WiZ"], "Nat Geo": ["National Geographic"],
    "Nat Geo Wild": ["NG WILD"], "Eurosport 1": ["EUROSPORT"], "Eurosport 2": ["EUROSPORT 2"],
    "YES Docu": ["yes דוקו"], "YES Israeli Cinema": ["yes קולנוע ישראלי"], "Bollywood": ["yesBollywood", "BollyShow"],
    "Luli": ["HOT Luli"],
}
DROP = {"hd", "fhd", "sd", "il", "channel", "tv", "the", "uk", "us", "ca", "cz"}

# Tennis Channel 1 is added by hand (no need to list it in channels.txt): id -> (display name, regex for its name in the extra source, part of the source URL)
EXTRA_ONLY = {
    "ch1623": ("US: Tennis Channel 1 HD", r"^(us\s*[:\-]\s*)?tennis\s*channel(\s*1)?(\s*hd)?(\.us)?$", "epg-us"),
    # Israeli "היסטוריה HD" (separate schedule from "ערוץ ההיסטוריה", which is ch1143): use tvg-id="hist_hd" in the m3u for the History FHD streams
    "hist_hd": ("IL: היסטוריה HD", r"^(il\s*[:\-]\s*)?היסטוריה\s*hd(\.il)?$", "epg-il"),
    # Israeli channels that the primary source does not carry but epg-il.xml does
    "2700": ("IL: Channel 98", r"^(il\s*[:\-]\s*)?ערוץ\s*98(\.il)?$", "epg-il"),
    "style_il": ("IL: The Style Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*הסטייל(\.il)?$", "epg-il"),
    "vacation_il": ("IL: The Vacation Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*הנופש(\.il)?$", "epg-il"),
    # MTV music channels (ids are the ones used in the m3u)
    "ch3896": ("IL: MTV Hits", r"^(il\s*[:\-]\s*)?mtv\s*hits(\.il)?$", "epg-il"),
    "ch3922": ("US: MTV Classic", r"^(us\s*[:\-]\s*)?mtv\s*classic(\.us)?$", "epg-us"),
    # Israeli music channel "מוזיקה il": its schedule exists only in the rv77 EPG (id 21505, same number as in the m3u stream)
    "21505": ("Music Channel [IL]", r"^music\s*channel\s*\[il\]$", "rv77"),
    # Israeli channels that epg-il.xml carries and that had no schedule in the m3u
    "entertainment-il": ("IL: HOT Entertainment", r"^(il\s*[:\-]\s*)?hot\s*entertainment(\.il)?$", "epg-il"),
    "game-show-il-hd": ("IL: Game Show Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*השעשועונים(\.il)?$", "epg-il"),
    "the-design-channel-il-hd": ("IL: Design Channel", r"^(il\s*[:\-]\s*)?ערוץ\s*העיצוב(\.il)?$", "epg-il"),
}
EXTRA_FIRST |= set(EXTRA_ONLY)   # Tennis Channel 1: drop the primary feed, use only the extra source
# Tennis Channel 1 and 2: put the tournament (first line of the description) in the title
PEEK = ("ch1143", "hist_hd")   # channels whose next 12 hours are listed at the end of report.txt
RETITLE = {"ch1623", "ch1624"}
GENERIC_TITLES = {"tennis today", "tennis today live", "second serve"}

def retitle(el):
    t, d = el.find("title"), el.find("desc")
    if t is None or d is None or not (d.text or "").strip():
        return
    if re.match(r"^tennis\s*channel(\s+live)?$", (t.text or "").strip(), re.I) and re.search(r"stories of the day", d.text, re.I):
        t.text = "Tennis Stories of the Day"   # the daily studio show: no tournament, give it a clear name
        return
    parts = [x.strip() for x in d.text.strip().split("\n", 1)]
    if len(parts) < 2 or not parts[0]:
        return
    first, rest = parts
    title = (t.text or "").strip()
    if first.lower() in title.lower():
        return
    cc = re.match(r"^center\s*court(\s+live)?\s*:?$", title, re.I)
    if cc:   # "Center Court" / "Center Court Live": drop the name, keep "Live" only when it is live
        is_live = bool(cc.group(1)) and not re.search(r"\blive\b", first, re.I)
        new_title = f"Live {first}" if is_live else first
    elif title.lower() in GENERIC_TITLES:
        new_title = f"Live: {first}" if title.lower().endswith("live") and not re.search(r"\blive\b", first, re.I) else first
    else:
        new_title = f"{title}: {first}"
    t.text = new_title
    d.text = rest if rest and rest.lower() != title.lower() else first

# ---- English translation of the German Sky Sport Tennis schedule (title / sub-title / description)
# Only the channels listed here are touched. If translating fails the original text is kept, so the EPG is never broken by it.
# Two free services are tried in turn (Google first, then MyMemory); long descriptions are cut into sentences and translated piece by piece.
TRANSLATE = {"ch1877", "ch492"}   # ch1877 = Sky Sport Tennis (German), ch492 = Bridge TV Classic (Russian)
TRANSLATE_CACHE = "translation_cache.json"
_tcache = {}
_tstats = {"new": 0, "cached": 0, "failed": 0, "fails_in_row": 0, "errors": []}

def _load_tcache():
    try:
        _tcache.update(json.load(open(TRANSLATE_CACHE, encoding="utf-8")))
    except Exception:
        pass

def _save_tcache():
    if not _tcache:
        return
    try:
        json.dump(_tcache, open(TRANSLATE_CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception:
        pass

def _google(txt):
    """free Google endpoint (POST, so long texts are fine); language auto-detected, English stays English"""
    data = urllib.parse.urlencode({"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": txt}).encode("utf-8")
    req = urllib.request.Request("https://translate.googleapis.com/translate_a/single", data=data,
                                 headers={"User-Agent": "Mozilla/5.0"})
    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
    return "".join(seg[0] for seg in res[0] if seg and seg[0])

def _mymemory(txt):
    """second service, used when Google refuses (max ~500 characters per request)"""
    url = "https://api.mymemory.translated.net/get?langpair=Autodetect|en&q=" + urllib.parse.quote(txt)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    res = json.loads(urllib.request.urlopen(req, timeout=20).read().decode("utf-8"))
    out = (res.get("responseData") or {}).get("translatedText") or ""
    if str(res.get("responseStatus")) != "200" or "MYMEMORY WARNING" in out.upper():
        raise RuntimeError("mymemory: " + out[:60])
    return out

PROVIDERS = [_google, _mymemory]

def _chunks(txt, limit=450):
    """split into pieces of at most `limit` characters, on sentence / line ends where possible"""
    parts, cur = [], ""
    for sent in re.split(r"(?<=[.!?\n])\s+", txt):
        if len(cur) + len(sent) + 1 <= limit:
            cur = (cur + " " + sent).strip()
        else:
            if cur: parts.append(cur)
            while len(sent) > limit:
                parts.append(sent[:limit]); sent = sent[limit:]
            cur = sent
    if cur: parts.append(cur)
    return parts

def _translate_piece(piece):
    for provider in PROVIDERS:
        for attempt in range(3):
            try:
                out = provider(piece).strip()
                if out:
                    time.sleep(0.3)
                    return out
            except Exception as e:
                if len(_tstats["errors"]) < 4:
                    _tstats["errors"].append(f"{provider.__name__}: {type(e).__name__} {str(e)[:60]}")
                time.sleep(1 + attempt)
    return None

def translate_text(txt):
    txt = (txt or "").strip()
    if not txt:
        return txt
    if txt in _tcache:
        _tstats["cached"] += 1
        return _tcache[txt]
    if _tstats["fails_in_row"] >= 6:          # both services are down/blocked: stop trying, keep the originals
        _tstats["failed"] += 1
        return txt
    outs = []
    for piece in _chunks(txt):
        o = _translate_piece(piece)
        if o is None:
            _tstats["failed"] += 1; _tstats["fails_in_row"] += 1
            return txt                         # not cached: it will be tried again next run
        outs.append(o)
    result = " ".join(outs)
    _tcache[txt] = result
    _tstats["new"] += 1; _tstats["fails_in_row"] = 0
    return result

def translate_el(el):
    for tag in ("title", "sub-title", "desc"):
        c = el.find(tag)
        if c is not None and (c.text or "").strip():
            c.text = translate_text(c.text)
            if c.get("lang"):
                c.set("lang", "en")

# ---- When an extra source cannot be downloaded (e.g. iptv-epg.org answered 403 to the GitHub runner), the channels that depend on it
# would end up empty. Then the programmes of the PREVIOUS epg.xml.gz are used for the parts that are now missing (never over real data).
PREVIOUS = "https://raw.githubusercontent.com/yorai123/my-epg/main/epg.xml.gz"

def load_previous(ids, lo, hi, local):
    for src in (local, PREVIOUS):
        try:
            if src.startswith("http") or os.path.exists(src):
                pprogs = read_source(to_file(src), lambda c, n: False, lambda c: c in ids, lo, hi)[1]
                if pprogs:
                    return pprogs, src
        except Exception:
            continue
    return {}, None

def history_sources(limit=40):
    """URLs of the previous versions of epg.xml.gz in this repo's git history (newest first), so that a broken build
    that was already committed (empty channels) can never poison the carry-over: we walk back to a version that has the data."""
    repo = os.environ.get("GITHUB_REPOSITORY", "yorai123/my-epg")
    hdr = {"User-Agent": "epg-builder", "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN"):
        hdr["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    url = f"https://api.github.com/repos/{repo}/commits?path={OUT}&per_page={limit}"
    data = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60).read().decode("utf-8"))
    return [(c["sha"][:7], f"https://raw.githubusercontent.com/{repo}/{c['sha']}/{OUT}") for c in data]

# ---- Channels whose primary feed sometimes loses the near-term part of the schedule (HOT 8 and HOT Cinema 1 on 23.11:
# the programmes from "now" until the evening were missing). The holes are filled, in this order, from the listed other ids of the same
# build (ch2633 is the identical "(ru)" feed of HOT Cinema 1) and then from the extra sources (ids as listed in extra_channels.txt).
# Real data is never overwritten: only the uncovered parts are filled.
GAP_FILL = {
    "ch1144": {"same_build": [],         "extra": ["HOT8.il", "20489", "20490"]},
    "ch1161": {"same_build": ["ch2633"], "extra": ["HOTCinema1.il", "20482"]},
}

# ---- Music IL (id 21505) runs the same schedule every day, but its source (rv77) often has a day with no data ("No data").
# For the channels in LOOP_FILL the holes are filled with the same time of day taken from a day that the source does deliver.
# Real data is never overwritten: only the uncovered parts are filled. Needs one continuous run of >= 24h in the source, else nothing is changed.
LOOP_FILL = {"21505"}

THIN_DAYS = 3.0          # a channel with less than this many days ahead is topped up from earlier builds (git history)
HEBREW_ONLY = {"ch1128"}  # Sport 1 IL: carried-over programmes must have a Hebrew title (earlier builds contain German Sport1 data)

def _setch(el, cid):
    el = copy.deepcopy(el); el.set("channel", cid); return el

def _carry_ok(cid, el):
    return cid not in HEBREW_ONLY or bool(re.search(r"[\u0590-\u05ff]", text_of(el, "title")))

def loop_fill(items, lo, hi, min_piece=dt.timedelta(minutes=5)):
    """items: sorted [(start, stop, el)]. Returns (items + filled pieces, number of pieces added)"""
    if not items:
        return items, 0
    runs, cur = [], [items[0]]
    for it in items[1:]:
        if it[0] == cur[-1][1]:
            cur.append(it)
        else:
            runs.append(cur); cur = [it]
    runs.append(cur)
    day = dt.timedelta(hours=24)
    good = [r for r in runs if r[-1][1] - r[0][0] >= day]
    if not good:
        return items, 0
    run = max(good, key=lambda r: r[0][0])           # the newest continuous run of at least 24h
    t0 = run[0][0]
    tpl = []
    for s, e, el in run:
        if s - t0 >= day:
            break
        tpl.append((s - t0, min(e - t0, day), el))
    covered = [(s, e) for s, e, _ in items]
    added = []
    k0 = int((lo - t0).total_seconds() // 86400) - 1
    k1 = int((hi - t0).total_seconds() // 86400) + 1
    for k in range(k0, k1 + 1):
        base = t0 + k * day
        for off_s, off_e, el in tpl:
            S, E = base + off_s, base + off_e
            if E <= lo or S >= hi:
                continue
            S, E = max(S, lo), min(E, hi)
            pieces = [(S, E)]
            for cs, ce in covered:                   # cut away what the source already covers
                nxt = []
                for ps, pe in pieces:
                    if ce <= ps or cs >= pe:
                        nxt.append((ps, pe))
                    else:
                        if ps < cs: nxt.append((ps, cs))
                        if ce < pe: nxt.append((ce, pe))
                pieces = nxt
            for ps, pe in pieces:
                if pe - ps >= min_piece:
                    added.append((ps, pe, copy.deepcopy(el)))
    return merge_programmes(items + added), len(added)

def load_ids(path="channels.txt"):
    return {l.strip() for l in open(path, encoding="utf-8") if l.strip()}

def parse_time(s):
    s = s.strip()
    base = dt.datetime.strptime(s[:14], "%Y%m%d%H%M%S")
    tz = dt.timezone.utc
    if len(s) > 14:
        off = s[14:].strip()
        if off and off[0] in "+-" and len(off) >= 5:
            sign = 1 if off[0] == "+" else -1
            tz = dt.timezone(sign * dt.timedelta(hours=int(off[1:3]), minutes=int(off[3:5])))
    return base.replace(tzinfo=tz)

def fmt_time(t):
    return t.strftime("%Y%m%d%H%M%S %z")

def norm_key(name):
    s = re.sub(r"\[.*?\]|\(.*?\)", " ", name.lower().replace("+", " plus "))
    s = re.sub(r"^\s*(il|uk|us|ca|cz)\s*:", "", s)
    words = [("sport" if w == "sports" else w) for w in re.sub(r"[^a-z0-9\u0590-\u05ff]+", " ", s).split()]   # "TNT Sports 1" == "TNT Sport 1"
    words = [w for w in words if w not in DROP]
    return "".join(sorted(words))

# ---- Country guard: norm_key drops "IL:" / "[IL]" / ".il", so "Sport 1 HD [IL]" collided with the GERMAN "Sport 1 HD" and
# the candidate that reaches furthest (the German one) was used -> Sport 1 showed German teleshopping. Now the country must agree.
CC = {"il", "uk", "us", "ca", "cz", "hk", "de", "pl", "ru", "ua", "ro", "tr"}
def country_of_ours(name):
    m = re.match(r"^\s*([A-Za-z]{2})\s*:", name or "")
    return m.group(1).lower() if m and m.group(1).lower() in CC else None

def country_of_extra(ecid, enames):
    for n in enames:
        m = re.search(r"\[([A-Za-z]{2})\]\s*$", n or "")
        if m and m.group(1).lower() in CC: return m.group(1).lower()
        m = re.match(r"^\s*([A-Za-z]{2})\s*[-:]\s", n or "")
        if m and m.group(1).lower() in CC: return m.group(1).lower()
    m = re.search(r"\.([a-z]{2})$", ecid or "")
    if m and m.group(1) in CC: return m.group(1)
    if any(re.search(r"[\u0590-\u05ff]", n or "") for n in enames): return "il"
    return None

def country_filter(cid_name, cands, ech):
    """same-country candidates win; untagged ones only if there is no same-country one; other countries are dropped"""
    mine = country_of_ours(cid_name)
    if not mine: return cands
    same, untagged = [], []
    for e in cands:
        c = country_of_extra(e, ech[e][0] if e in ech else [])
        if c == mine: same.append(e)
        elif c is None: untagged.append(e)
    return same or untagged

DEBUG_MATCH = {"ch1128", "ch1129", "ch1130", "ch1131", "ch2628", "ch233", "ch236", "ch334", "ch2002", "ch1498", "ch335"}   # Sport 1-4/6, TNT, Sky Tennis: matching is listed in report.txt
ALIAS = {}
def _build_alias():
    for k, vs in ALIAS_RAW.items():
        ALIAS.setdefault(norm_key(k), []).extend(norm_key(v) for v in vs)

def to_file(src):
    """download (or copy) a source into a temp file and return its path (handles .gz)"""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xml")
    if src.startswith("http"):
        hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                "Accept": "application/xml,text/xml,application/gzip,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9",
                "Referer": src.split("/files/")[0] + "/"}
        raw, err = None, None
        for attempt in range(3):               # a 403 / 5xx from a busy source is often temporary: wait and try again
            try:
                raw = urllib.request.urlopen(urllib.request.Request(src, headers=hdrs), timeout=300)
                break
            except Exception as e:
                err = e
                if getattr(e, "code", None) == 403 and attempt >= 1: break   # a real block (GitHub runner IP), waiting longer does not help
                if attempt < 2: time.sleep(20 * (attempt + 1))
        if raw is None:
            raise err
    else:
        raw = open(src, "rb")
    head = raw.read(2)
    class Chain:
        def __init__(self, first, rest): self.first, self.rest = first, rest
        def read(self, n=-1):
            if self.first:
                d, self.first = self.first, b""
                return d + (self.rest.read(n - len(d)) if n and n > 0 else self.rest.read())
            return self.rest.read(n)
    c = Chain(head, raw)
    src_stream = gzip.GzipFile(fileobj=c) if head == b"\x1f\x8b" else c
    shutil.copyfileobj(src_stream, tmp, 1024 * 1024)
    tmp.close()
    return tmp.name

def text_of(el, tag):
    c = el.find(tag)
    return (c.text or "").strip() if c is not None else ""

def signature(p):
    return (text_of(p, "title"), text_of(p, "sub-title"), text_of(p, "desc"))

def merge_programmes(items):
    items.sort(key=lambda x: (x[0], x[1]))
    out = []
    for start, stop, el in items:
        if out:
            pstart, pstop, pel = out[-1]
            if start == pstart:
                if stop > pstop:
                    out[-1] = (pstart, stop, pel)
                continue
            if signature(el) == signature(pel) and (start - pstop).total_seconds() <= MERGE_GAP_SECONDS:
                out[-1] = (pstart, max(pstop, stop), pel)
                continue
        out.append((start, stop, el))
    return out

def fill_gaps(base, backup):
    """keep every programme in base; add the parts of backup that fall where base has nothing"""
    base = sorted(base, key=lambda x: x[0])
    out = list(base)
    for s, e, el in backup:
        cur = s
        for bs, be, _ in base:
            if be <= cur: continue
            if bs >= e: break
            if bs > cur: out.append((cur, bs, copy.deepcopy(el)))
            cur = max(cur, be)
            if cur >= e: break
        if cur < e: out.append((cur, e, copy.deepcopy(el)))
    return out

def _il_tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Asia/Jerusalem")
    except Exception:
        return dt.timezone(dt.timedelta(hours=2))

SEARCH_SHOW = re.compile(r"great escapes|הבריחות הגדולות|בריחות גדולות", re.I)   # report.txt lists which channel ids carry this show

def find_show(path, label, lo, hi):
    """scan a whole source for SEARCH_SHOW; returns report lines: which channel ids carry the show and when"""
    il = _il_tz()
    names, hits = {}, defaultdict(list)
    ctx = ET.iterparse(path, events=("start", "end"))
    _, root = next(ctx)
    for ev, el in ctx:
        if ev != "end" or el.tag not in ("channel", "programme"):
            continue
        if el.tag == "channel":
            names[el.get("id")] = " / ".join((d.text or "").strip() for d in el.findall("display-name"))[:40]
        else:
            title = text_of(el, "title")
            if SEARCH_SHOW.search(title) or SEARCH_SHOW.search(text_of(el, "desc")[:300]):
                try:
                    st = parse_time(el.get("start"))
                    if lo <= st <= hi: hits[el.get("channel")].append((st, title))
                except Exception:
                    pass
        root.clear()
    out = [f"SEARCH [{label}]: " + (f"{len(hits)} channels carry it" if hits else "not found")]
    for cid, lst in sorted(hits.items(), key=lambda kv: -len(kv[1]))[:12]:
        lst.sort()
        out.append(f"  {cid} | {names.get(cid, '')} | x{len(lst)} | {lst[0][0].astimezone(il):%a %d/%m %H:%M} -> {lst[-1][0].astimezone(il):%a %d/%m %H:%M} | {lst[0][1][:40]}")
    return out

def read_source(path, keep_channel, keep_programme_channel, lo, hi):
    """one pass: returns (channels{id:[names]}, programmes{id:[(s,e,el)]}, total_seen)"""
    channels, progs, seen = {}, defaultdict(list), 0
    ctx = ET.iterparse(path, events=("start", "end"))
    _, root = next(ctx)
    for ev, el in ctx:
        if ev != "end" or el.tag not in ("channel", "programme"):
            continue
        if el.tag == "channel":
            cid = el.get("id")
            names = [(d.text or "").strip() for d in el.findall("display-name")]
            if keep_channel(cid, names):
                channels[cid] = (names, el)
        else:
            seen += 1
            cid = el.get("channel")
            if keep_programme_channel(cid):
                try:
                    s = parse_time(el.get("start")); e = parse_time(el.get("stop") or el.get("start"))
                    if e >= lo and s <= hi:
                        progs[cid].append((s, e, el))
                except Exception:
                    pass
        root.clear()
    return channels, progs, seen

def main(src=PRIMARY, out=OUT, ids_file="channels.txt", now=None, report=REPORT, extras=None, extra_list=EXTRA_LIST):
    extras = EXTRAS if extras is None else extras
    ids = load_ids(ids_file) | set(EXTRA_ONLY)
    _load_tcache()
    now = now or dt.datetime.now(dt.timezone.utc)
    lo = now - dt.timedelta(hours=KEEP_PAST_HOURS); hi = now + dt.timedelta(days=MAX_DAYS_AHEAD)
    path = to_file(src)
    channels, progs, seen = read_source(path, lambda c, n: c in ids, lambda c: c in ids, lo, hi)
    search_lines = []
    try: search_lines += find_show(path, "primary", now - dt.timedelta(hours=12), hi)
    except Exception as e: search_lines.append(f"SEARCH primary failed: {e}")
    merged = {cid: merge_programmes(list(progs.get(cid, []))) for cid in ids}
    names = {cid: (channels[cid][0][0] if cid in channels and channels[cid][0] else NAME_FALLBACK.get(cid, "")) for cid in ids}
    for cid, (nm, _, _) in EXTRA_ONLY.items():
        names[cid] = names[cid] or nm
    origin = {(cid, m[0]): "primary" for cid in ids for m in merged[cid]}   # for the PEEK section of report.txt
    lines = [f"built: {now:%Y-%m-%d %H:%M} UTC | primary programmes seen: {seen}"]
    # ---- extra sources: extend the days ahead
    _build_alias()
    our_keys = {cid: norm_key(names[cid]) for cid in ids if names[cid]}
    ext_note, listing, extended_ids, extra_keys = [], [], set(), set()
    cleared = set()
    gap_items = defaultdict(list)   # GAP_FILL: [(source label, [(s, e, el)])] per channel
    backup = {}     # EXTRA_ONLY channels: the primary feed, used only to fill gaps the extra source leaves
    for ex in extras:
        try:
            epath = to_file(ex)
            try: search_lines += find_show(epath, ex.rsplit('/', 1)[-1], now - dt.timedelta(hours=12), hi)
            except Exception as e2: search_lines.append(f"SEARCH {ex} failed: {e2}")
            ech, _, _ = read_source(epath, lambda c, n: True, lambda c: False, lo, hi)   # pass 1: channel names only
            by_key = {}
            for ecid, (enames, _) in ech.items():
                listing.append(f"{ecid} | {' / '.join(enames)}")
                for k in {norm_key(n) for n in enames if n} | {norm_key(ecid.split('.')[0])}:
                    if k: by_key.setdefault(k, []).append(ecid); extra_keys.add(k)
            plan = {}   # our id -> candidate extra ids (best guesses first)
            for cid, k in our_keys.items():
                cands = []
                for kk in [k] + ALIAS.get(k, []):
                    cands += [e for e in by_key.get(kk, []) if e not in cands]
                cands = country_filter(names[cid], cands, ech)
                if cands: plan[cid] = cands
            for cid, (_, rx, hint) in EXTRA_ONLY.items():   # Tennis Channel 1: match by name in the chosen source
                if hint in ex:
                    hits = [e for e, (en, _) in ech.items() if any(re.match(rx, n.strip(), re.I) for n in en + [e])]
                    ext_note.append(f"EXTRA_ONLY {cid} <- {ex}: " + (", ".join(hits) if hits else "NO MATCH (look in extra_channels.txt)"))
                    if hits: plan[cid] = hits
            wanted = {e for c in plan.values() for e in c}
            for dcid in DEBUG_MATCH:
                if dcid in plan: ext_note.append(f"MATCH {dcid} {names[dcid][:24]} <- {ex.rsplit('/', 1)[-1]}: {plan[dcid]}")
            gf_wanted = {x for c in GAP_FILL.values() for x in c["extra"] if x in ech}
            wanted |= gf_wanted
            _, eprog, _ = read_source(epath, lambda c, n: False, lambda c: c in wanted, lo, hi)   # pass 2: only matched channels
            for gcid, gcfg in GAP_FILL.items():
                for gx in gcfg["extra"]:
                    if eprog.get(gx):
                        gitems = []
                        for gs, ge, gel in eprog[gx]:
                            if text_of(gel, "title").strip().lower() == "no data": continue
                            gel = copy.deepcopy(gel); gel.set("channel", gcid); gitems.append((gs, ge, gel))
                        gap_items[gcid].append((ex.rsplit("/", 1)[-1] + " " + gx, gitems))
        except Exception as e:
            ext_note.append(f"extra source FAILED: {ex} ({type(e).__name__}: {str(e)[:80]})"); continue
        matched = 0
        for cid, cands in plan.items():
            cands = [e for e in cands if eprog.get(e)]
            if not cands: continue
            if cid in EXTRA_FIRST and cid not in cleared:
                if cid in EXTRA_ONLY: backup[cid] = merged[cid]
                merged[cid] = []; cleared.add(cid)      # drop the primary feed for these channels
            ecid = max(cands, key=lambda e: max(x[1] for x in eprog[e]))   # the candidate that reaches furthest
            if cid in DEBUG_MATCH:
                nod = sum(1 for x in eprog[ecid] if text_of(x[2], "title").strip().lower() == "no data")
                ext_note.append(f"  USED {cid} <- {ecid}: {len(eprog[ecid])} progs ({nod} 'no data'), reaches {max(x[1] for x in eprog[ecid]):%m-%d %H:%M}, primary ends {max((m[1] for m in merged[cid]), default=None)}")
            last = max((m[1] for m in merged[cid]), default=None)
            add = []
            for s, e, el in eprog[ecid]:
                if text_of(el, "title").strip().lower() == "no data": continue   # placeholder programmes of the extra sources
                el = copy.deepcopy(el)
                if last is not None:
                    if e <= last: continue
                    if s < last: s = last
                if e > s:
                    el.set("channel", cid); add.append((s, e, el))
                    origin[(cid, s)] = ex.rsplit("/", 1)[-1] + " " + ecid
            if add:
                merged[cid] = merge_programmes(merged[cid] + add); matched += 1; extended_ids.add(cid)
        ext_note.append(f"extra source ok: {ex} | channels in it: {len(ech)} | my channels extended: {matched}")
    for cid, old_items in backup.items():       # Tennis Channel 1: extra source first, primary only where the extra has no programme
        if merged[cid]:
            before = len(merged[cid])
            merged[cid] = merge_programmes(fill_gaps(merged[cid], old_items))
            ext_note.append(f"gap-fill {cid}: {len(merged[cid]) - before} programmes added from the primary source")
    thin = {c for c in ids if not merged[c] or merged[c][-1][1] < now + dt.timedelta(days=THIN_DAYS)}
    if any(n.startswith("extra source FAILED") for n in ext_note) or thin:
        ext_note.append(f"CARRY-OVER trigger: {len(thin)} channels have < {THIN_DAYS} days ahead")
        try:
            prev, psrc = load_previous(ids, lo, hi, out)
            total = 0
            for cid in sorted(ids):
                old_items = prev.get(cid)
                if not old_items: continue
                before = len(merged[cid])
                merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted([(a, b, _setch(el, cid)) for a, b, el in old_items if _carry_ok(cid, el)], key=lambda x: x[0])))
                if len(merged[cid]) > before:
                    total += len(merged[cid]) - before
                    ext_note.append(f"CARRY-OVER {cid}: {len(merged[cid]) - before} programmes from the previous epg.xml.gz")
            ext_note.append(f"CARRY-OVER done: {total} programmes added from {psrc}" if psrc else "CARRY-OVER: no previous epg.xml.gz could be read")
            # the previous file may itself be a broken build (empty channels): walk back through the git history until the empty
            # channels (and the channels that depend on the failed extra sources) are filled, at most 12 downloads, stop after 3 without gain
            need = {c for c in ids if not merged[c]} | set(EXTRA_ONLY) | {c for c in ids if merged[c] and merged[c][-1][1] < now + dt.timedelta(days=THIN_DAYS)}
            if need:
                try:
                    hist, tries, idle = history_sources(), 0, 0
                    for sha, url in hist:
                        if tries >= 24 or idle >= 8: break
                        tries += 1
                        try:
                            hprogs = read_source(to_file(url), lambda c, n: False, lambda c: c in need, lo, hi)[1]
                        except Exception as e:
                            ext_note.append(f"HISTORY {sha}: could not read ({type(e).__name__})"); idle += 1; continue
                        gain = 0
                        for cid in sorted(need):
                            old_items = hprogs.get(cid)
                            if not old_items: continue
                            before = len(merged[cid])
                            merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted([(a, b, _setch(el, cid)) for a, b, el in old_items if _carry_ok(cid, el)], key=lambda x: x[0])))
                            gain += max(0, len(merged[cid]) - before)
                        idle = 0 if gain else idle + 1
                        if gain: ext_note.append(f"HISTORY {sha}: {gain} programmes added")
                except Exception as e:
                    ext_note.append(f"HISTORY FAILED: {type(e).__name__} {str(e)[:80]}")
        except Exception as e:
            ext_note.append(f"CARRY-OVER FAILED: {type(e).__name__} {str(e)[:80]} (current data kept)")
    for cid, gcfg in GAP_FILL.items():
        if cid not in merged: continue
        try:
            tried = []
            for sib in gcfg["same_build"]:
                tried.append((sib, [(a, b, _setch(el, cid)) for a, b, el in merged.get(sib, [])]))
            tried += gap_items.get(cid, [])
            for label, pieces in tried:
                before = len(merged[cid])
                if pieces:
                    merged[cid] = merge_programmes(fill_gaps(merged[cid], sorted(pieces, key=lambda x: x[0])))
                ext_note.append(f"GAP-FILL {cid} <- {label}: {len(merged[cid]) - before} programmes added")
        except Exception as e:
            ext_note.append(f"GAP-FILL {cid} FAILED: {type(e).__name__} {str(e)[:80]} (real data kept)")
    for cid in sorted(LOOP_FILL & set(ids)):
        try:
            merged[cid], n_add = loop_fill(merged[cid], lo, hi)
            ext_note.append(f"LOOP-FILL {cid}: {n_add} programmes added from the daily loop" if n_add else f"LOOP-FILL {cid}: nothing to fill")
        except Exception as e:
            ext_note.append(f"LOOP-FILL {cid} FAILED: {type(e).__name__} {str(e)[:80]} (real data kept)")
    lines += ext_note
    lines.append(f"{'channel':10} {'name':32} {'progs':>5}  coverage")
    kept = after = 0
    with gzip.open(out, "wt", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv generator-info-name="my-filtered-epg">\n')
        for cid in sorted(ids, key=lambda s: (len(s), s)):
            if cid in channels:
                f.write(ET.tostring(channels[cid][1], encoding="unicode"))
            elif cid in EXTRA_ONLY:
                f.write(f'<channel id="{cid}"><display-name>{EXTRA_ONLY[cid][0]}</display-name></channel>\n')
        for cid in sorted(ids, key=lambda s: (len(s), s)):
            items = merged[cid]; kept += len(progs.get(cid, [])); after += len(items)
            for s, e, el in items:
                if cid in RETITLE: retitle(el)
                if cid in TRANSLATE: translate_el(el)
                el.set("start", fmt_time(s)); el.set("stop", fmt_time(e)); el.set("channel", cid)
                f.write(ET.tostring(el, encoding="unicode"))
            cov = f"{items[0][0]:%m-%d %H:%M} -> {items[-1][1]:%m-%d %H:%M}" if items else "NO PROGRAMMES"
            lines.append(f"{cid:10} {names[cid][:32]:32} {len(items):5}  {cov}")
        f.write("</tv>\n")
    short = [(cid, merged[cid][-1][1] if merged[cid] else now) for cid in ids if not merged[cid] or merged[cid][-1][1] < now + dt.timedelta(days=WANT_DAYS)]
    lines.append(f"SHORT (< {WANT_DAYS} days ahead): {len(short)} of {len(ids)} channels")
    for cid, end in sorted(short, key=lambda x: x[1]):
        hint = difflib.get_close_matches(our_keys.get(cid, ""), list(extra_keys), n=2, cutoff=0.6) if extra_keys else []
        lines.append(f"  short {cid:8} {names[cid][:30]:30} ends {end:%m-%d %H:%M}" + (f" | similar in extras: {hint}" if hint else ""))
    il = _il_tz()
    lines.append("PEEK: next 24 hours (Israel time) | title [source]")
    for cid in PEEK:
        if cid not in merged: continue
        lines.append(f"  {cid} {names.get(cid, '')}")
        for s, e, el in merged[cid]:
            if e > now and s < now + dt.timedelta(hours=24):
                lines.append(f"    {s.astimezone(il):%a %H:%M} {text_of(el, 'title')[:45]} [{origin.get((cid, s), 'primary/gap')}]")
    lines.append(f"TRANSLATE {sorted(TRANSLATE)}: {_tstats['new']} new, {_tstats['cached']} from cache, {_tstats['failed']} failed (kept in original language)")
    if _tstats["errors"]: lines.append("TRANSLATE errors: " + " | ".join(_tstats["errors"]))
    _save_tcache()
    lines += search_lines
    lines.append(f"total: {kept} kept from primary, {after} after merging/extending")
    open(report, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    if listing:
        open(extra_list, "w", encoding="utf-8").write("\n".join(sorted(listing)) + "\n")
    print("\n".join(lines[:4]), "...", lines[-1], sep="\n")
    if after == 0:
        sys.exit("ERROR: no programmes kept - not publishing an empty EPG")

if __name__ == "__main__":
    main(*(sys.argv[1:2] or []))
