#!/usr/bin/env python3
# Manta Api - penyedia REST API gratis tanpa API key. Hanya library bawaan Python.
# Jalankan: python3 server.py [port]   ->  http://localhost:8080
import html, json, os, re, sys, time, socket, threading, ipaddress
import textwrap
import xml.etree.ElementTree as ET
import urllib.request, urllib.error
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, urlencode

PORT = int(os.environ.get("PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8080))
DIR = os.path.dirname(os.path.abspath(__file__))
UA = "MantaApi/1.0 (hobby project)"
LOG, STAT, HITS, CACHE, LK = deque(maxlen=40), {"total": 0, "ok": 0, "err": 0, "t0": time.time()}, {}, {}, threading.Lock()


class E(Exception):
    def __init__(s, m, c=400):
        super().__init__(m)
        s.c = c


def get(u, t=15, raw=False):
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=t)
        s = r.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise E("Data tidak ditemukan", 404) if e.code == 404 else E("Sumber membatasi permintaan (" + str(e.code) + "), coba lagi sebentar lagi" if e.code in (403, 429) else f"Sumber data error ({e.code})", 502)
    except Exception:
        raise E("Sumber data tidak terjangkau, coba lagi", 502)
    if raw:
        return s
    try:
        return json.loads(s)
    except ValueError:
        raise E("Respons sumber tidak valid", 502)


def cache(k, ttl, fn):
    with LK:
        h = CACHE.get(k)
        if h and h[0] > time.time():
            return h[1]
    v = fn()
    with LK:
        if len(CACHE) > 400:
            CACHE.clear()
        CACHE[k] = (time.time() + ttl, v)
    return v


def prm(p, k, n=200, req=True, d=""):
    v = (p.get(k, [d])[0] or "").strip()
    if req and not v:
        raise E(f"Parameter '{k}' wajib diisi")
    if len(v) > n:
        raise E(f"Parameter '{k}' terlalu panjang (maks {n})")
    return v


WMO = {0: "Cerah", 1: "Cerah berawan", 2: "Berawan", 3: "Mendung", 45: "Berkabut", 48: "Kabut beku",
       51: "Gerimis", 53: "Gerimis", 55: "Gerimis lebat", 61: "Hujan ringan", 63: "Hujan", 65: "Hujan lebat",
       71: "Salju", 80: "Hujan lokal", 81: "Hujan lokal", 82: "Hujan lokal lebat", 95: "Badai petir",
       96: "Badai petir + es", 99: "Badai petir + es"}


TAG = re.compile(r"<[^>]+>")


def clean(t):
    return html.unescape(TAG.sub("", t or "")).strip()


AI_LOCK, AI_LAST = threading.Lock(), [0.0]
POLL = {"chatgpt": "openai", "qwen": "qwen-coder", "mistral": "mistral", "deepseek": "deepseek", "llama": "openai"}
BASES = {"ovh": "https://oai.endpoints.kepler.ai.cloud.ovh.net/v1", "unturf": "https://hermes.ai.unturf.com/v1"}
ORDER = {"chatgpt": ("poll", "ovh", "unturf"), "qwen": ("ovh", "poll", "unturf"), "llama": ("ovh", "unturf", "poll"),
         "mistral": ("poll", "ovh", "unturf"), "deepseek": ("ovh", "poll", "unturf")}


def post_json(u, body, t=50):
    req = urllib.request.Request(u, data=json.dumps(body).encode(), headers={
        "User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=t).read(2_000_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        raise E(f"HTTP {e.code}", 502)
    except Exception:
        raise E("tidak terjangkau", 502)


def a_ai(p, ip, fam="chatgpt"):
    q = prm(p, "q", 600)
    msgs, fails = [{"role": "user", "content": q}], []
    for prov in ORDER[fam]:
        try:
            if prov == "poll":
                model = POLL[fam]
                with AI_LOCK:
                    w = 4 - (time.time() - AI_LAST[0])
                    if w > 0:
                        time.sleep(w)
                    try:
                        d = post_json("https://text.pollinations.ai/openai", {"model": model, "messages": msgs, "referrer": "MantaApi"})
                    finally:
                        AI_LAST[0] = time.time()
            else:
                base = BASES[prov]
                ms = cache("m" + base, 3600, lambda: [m["id"] for m in get(base + "/models", 10).get("data", [])])
                model = next((m for m in ms if fam in m.lower()), ms[0] if ms else None)
                if not model:
                    raise E("tidak ada model")
                d = post_json(base + "/chat/completions", {"model": model, "messages": msgs, "max_tokens": 700})
            a = ((d.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
            if not a:
                raise E("jawaban kosong")
            return {"family": fam, "provider": prov, "model": model, "question": q, "answer": a, **({"fallback": fails} if fails else {})}
        except E as e:
            fails.append(f"{prov}: {e}")
    raise E("Semua penyedia AI gratis sedang sibuk atau down (" + "; ".join(fails)[:220] + "). Coba lagi 15-30 detik lagi.", 503)


def a_weather(p, ip, kind=None):
    q = prm(p, "q", 80)
    g = cache("g" + q.lower(), 86400, lambda: get("https://geocoding-api.open-meteo.com/v1/search?" + urlencode({"name": q, "count": 10, "language": "id"})))
    rs = g.get("results") or []
    r = next((x for x in rs if kind and str(x.get("feature_code", "")).startswith(kind)), rs[0] if rs else None)
    if not r:
        raise E("Lokasi tidak ditemukan (coba kota, kabupaten, provinsi, atau negara)", 404)
    f = cache(f"w{r['latitude']:.2f}{r['longitude']:.2f}", 600, lambda: get(
        "https://api.open-meteo.com/v1/forecast?" + urlencode({
            "latitude": r["latitude"], "longitude": r["longitude"], "timezone": "auto", "forecast_days": 3,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,precipitation,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"})))
    c, d = f["current"], f["daily"]
    return {"location": {"name": r.get("name"), "admin": r.get("admin1"), "country": r.get("country"),
                         "lat": r["latitude"], "lon": r["longitude"], "timezone": f.get("timezone")},
            "current": {"temp_c": c["temperature_2m"], "feels_c": c["apparent_temperature"],
                        "humidity": c["relative_humidity_2m"], "wind_kmh": c["wind_speed_10m"],
                        "rain_mm": c["precipitation"], "condition": WMO.get(c["weather_code"], "Tidak diketahui")},
            "forecast": [{"date": d["time"][i], "min_c": d["temperature_2m_min"][i], "max_c": d["temperature_2m_max"][i],
                          "rain_chance": d["precipitation_probability_max"][i],
                          "condition": WMO.get(d["weather_code"][i], "-")} for i in range(len(d["time"]))]}


def a_ip(p, ip):
    t = prm(p, "ip", 100, False)
    if not t:
        t = ip if not ipaddress.ip_address(ip).is_private else ""
    elif not re.fullmatch(r"[A-Za-z0-9.:-]+", t):
        raise E("IP atau domain tidak valid")
    d = cache("ip" + t, 3600, lambda: get(f"http://ip-api.com/json/{quote(t)}?fields=66846719"))
    if d.get("status") != "success":
        raise E("IP tidak ditemukan atau tidak valid", 404)
    return {k: d.get(k) for k in ("query", "country", "countryCode", "regionName", "city", "zip", "lat", "lon",
                                  "timezone", "isp", "org", "as", "mobile", "proxy", "hosting")}


def a_novel(p, ip):
    q = prm(p, "q", 80)
    d = cache("n" + q.lower(), 1800, lambda: get("https://openlibrary.org/search.json?" + urlencode({
        "q": q, "limit": 8, "fields": "key,title,author_name,first_publish_year,cover_i,subject,number_of_pages_median"})))

    def desc(w):
        try:
            x = get("https://openlibrary.org" + w["key"] + ".json", 8).get("description", "")
            return (x.get("value") if isinstance(x, dict) else x) or ""
        except E:
            return ""
    docs = d.get("docs", [])
    with ThreadPoolExecutor(6) as ex:
        ds = list(ex.map(desc, docs))
    return {"query": q, "results": [{
        "title": w.get("title"), "author": ", ".join(w.get("author_name", [])[:3]), "year": w.get("first_publish_year"),
        "pages": w.get("number_of_pages_median"), "subjects": w.get("subject", [])[:6],
        "description": ds[i][:600], "cover": f"https://covers.openlibrary.org/b/id/{w['cover_i']}-L.jpg" if w.get("cover_i") else None,
        "url": "https://openlibrary.org" + w["key"]} for i, w in enumerate(docs)]}


def tr_en(q):
    try:
        d = get("https://api.mymemory.translated.net/get?" + urlencode({"q": q, "langpair": "id|en"}), 10)
        t = ((d.get("responseData") or {}).get("translatedText") or "").strip()
        return t if t and t.lower() != q.lower() and len(t) < 100 else ""
    except E:
        return ""


def a_image(p, ip):
    q = prm(p, "q", 80)
    pg = prm(p, "page", 3, False, "1")
    page = max(1, min(10, int(pg))) if pg.isdigit() else 1

    def search(qq):
        d = cache(f"i{qq.lower()}{page}", 1800, lambda: get("https://commons.wikimedia.org/w/api.php?" + urlencode({
            "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": 20,
            "gsrsearch": qq + " filetype:bitmap", "gsroffset": (page - 1) * 20, "prop": "imageinfo",
            "iiprop": "url|extmetadata", "iiurlwidth": 500}), 20))
        pg_ = (d.get("query") or {}).get("pages", {})
        out = []
        for x in sorted(pg_.values(), key=lambda z: z.get("index", 0)):
            i = (x.get("imageinfo") or [{}])[0]
            if i.get("thumburl"):
                lic = (i.get("extmetadata") or {}).get("LicenseShortName", {}).get("value", "")
                out.append({"title": re.sub(r"^File:|\.\w+$", "", x["title"]), "thumbnail": i["thumburl"],
                            "image": i.get("url"), "source": i.get("descriptionurl"), "license": lic})
        return out
    out, used = search(q), q
    if not out:  # kata bahasa Indonesia sering kosong di Commons, coba terjemahan Inggris
        t = tr_en(q)
        if t:
            out, used = search(t), t
    return {"query": q, "searched_as": used, "page": page, "results": out}


def a_video(p, ip, only=None):
    u = prm(p, "url", 300)
    h = (urlparse(u).hostname or "").lower()
    if only == "yt" and "youtu" not in h:
        raise E("Link harus dari youtube.com atau youtu.be")
    if only == "tt" and not h.endswith("tiktok.com"):
        raise E("Link harus dari tiktok.com")
    if h.endswith("tiktok.com"):
        o = "https://www.tiktok.com/oembed?url="
    elif h in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"):
        o = "https://www.youtube.com/oembed?format=json&url="
    else:
        raise E("Hanya URL tiktok.com atau youtube.com")
    d = get(o + quote(u, safe=""))
    return {"title": d.get("title"), "author": d.get("author_name"), "author_url": d.get("author_url"),
            "thumbnail": d.get("thumbnail_url"), "platform": d.get("provider_name") or h}


BROWSER = {"User-Agent": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9"}


def page(u, extra=None):
    h = dict(BROWSER)
    h.update(extra or {})
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=15)
        return r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise E("Akun tidak ditemukan", 404)
        raise E(f"Platform menolak permintaan ({e.code}), coba lagi nanti", 502)
    except Exception:
        raise E("Platform tidak terjangkau", 502)


def a_tiktok(p, ip):
    u = prm(p, "username", 40).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9._]{1,30}", u):
        raise E("Username TikTok tidak valid")

    def go():
        s = page(f"https://www.tiktok.com/@{u}")
        m = re.search(r'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', s, re.S)
        if not m:
            raise E("TikTok memblokir atau mengubah halamannya, coba lagi nanti", 502)
        try:
            d = json.loads(m.group(1))["__DEFAULT_SCOPE__"]["webapp.user-detail"]
        except (ValueError, KeyError):
            raise E("Data profil TikTok tidak terbaca, coba lagi nanti", 502)
        ui = d.get("userInfo") or {}
        us, st = ui.get("user") or {}, ui.get("stats") or {}
        if not us:
            raise E("Akun TikTok tidak ditemukan", 404)
        return {"username": us.get("uniqueId"), "nickname": us.get("nickname"), "bio": us.get("signature"),
                "verified": us.get("verified"), "private": us.get("privateAccount"),
                "avatar": us.get("avatarLarger") or us.get("avatarMedium"),
                "followers": st.get("followerCount"), "following": st.get("followingCount"),
                "likes": st.get("heartCount", st.get("heart")), "videos": st.get("videoCount"),
                "friends": st.get("friendCount"), "profile_url": f"https://www.tiktok.com/@{us.get('uniqueId') or u}"}
    return cache("tt" + u.lower(), 600, go)


def a_youtube(p, ip):
    h = prm(p, "handle", 100).strip()
    if "youtube.com/" in h:
        h = h.split("youtube.com/")[-1].split("/")[0].split("?")[0]
    h = h.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,60}", h):
        raise E("Handle atau channel ID YouTube tidak valid")
    url = f"https://www.youtube.com/channel/{h}" if re.fullmatch(r"UC[\w-]{22}", h) else f"https://www.youtube.com/@{h}"

    def go():
        s = page(url, {"Cookie": "CONSENT=YES+cb; SOCS=CAI"})
        c = re.search(r'"channelId":"(UC[\w-]{22})"', s) or re.search(r'channel_id=(UC[\w-]{22})', s)
        if not c:
            raise E("Channel YouTube tidak ditemukan", 404)

        def og(k):
            m = re.search(r'<meta property="og:%s" content="([^"]*)"' % k, s)
            return html.unescape(m.group(1)) if m else None
        sub = re.search(r'"subscriberCountText":\{[^}]*?"simpleText":"([^"]+)"', s) or re.search(r'([\d.,]+[KMB]?) subscribers', s)
        vid = re.search(r'([\d.,]+[KMB]?) videos', s)
        videos = []
        try:
            root = ET.fromstring(get("https://www.youtube.com/feeds/videos.xml?channel_id=" + c.group(1), 12, True).encode())
            ns = {"a": "http://www.w3.org/2005/Atom", "m": "http://search.yahoo.com/mrss/"}
            for e in root.findall("a:entry", ns)[:5]:
                st = e.find("m:group/m:community/m:statistics", ns)
                videos.append({"title": e.findtext("a:title", namespaces=ns), "url": e.find("a:link", ns).get("href"),
                               "published": e.findtext("a:published", namespaces=ns),
                               "views": int(st.get("views")) if st is not None else None})
        except (E, ET.ParseError, AttributeError, ValueError):
            pass
        return {"channel_id": c.group(1), "name": og("title"), "description": og("description"), "avatar": og("image"),
                "subscribers": sub.group(1) if sub else None, "videos_total": vid.group(1) if vid else None,
                "latest_videos": videos, "channel_url": og("url") or url}
    return cache("yt" + h.lower(), 600, go)


def a_ipdomain(p, ip):
    return a_ip({"ip": [prm(p, "domain", 100)]}, ip)


def mdl_items(d):
    r = d.get("results", d.get("data", d)) if isinstance(d, dict) else d
    r = r.get("dramas", r) if isinstance(r, dict) else r
    out = []
    for x in (r if isinstance(r, list) else [])[:20]:
        if isinstance(x, dict):
            sl = x.get("slug") or ""
            out.append({"title": x.get("title") or x.get("name"), "year": x.get("year"), "type": x.get("type"),
                        "country": x.get("country"), "rating": x.get("rating") or x.get("score"),
                        "synopsis": x.get("synopsis") or x.get("description"),
                        "cover": x.get("thumb") or x.get("thumbnail") or x.get("image") or x.get("cover"),
                        "url": x.get("url") or (f"https://mydramalist.com/{sl}" if sl else None)})
    return out


KURY = "https://kuryana.vercel.app/search/q/"
KURY2 = "https://my-drama-list-api-ten.vercel.app/api/search/q/"


def a_mdl(p, ip, base=KURY):
    q = prm(p, "q", 80)
    return {"query": q, "source": "MyDramaList", "results": mdl_items(cache("mdl" + base + q.lower(), 900, lambda: get(base + quote(q, safe=""), 25)))}


def a_tvmaze(p, ip):
    q = prm(p, "q", 80)
    d = cache("tv" + q.lower(), 900, lambda: get("https://api.tvmaze.com/search/shows?q=" + quote(q)))
    out = []
    for x in d[:20]:
        s_ = x.get("show") or {}
        net = s_.get("network") or s_.get("webChannel") or {}
        cc = (net.get("country") or {}).get("code")
        out.append({"title": s_.get("name"), "year": (s_.get("premiered") or "")[:4], "language": s_.get("language"),
                    "country": cc, "chinese": s_.get("language") in ("Chinese", "Mandarin") or cc in ("CN", "TW", "HK"),
                    "genres": s_.get("genres"), "status": s_.get("status"), "rating": (s_.get("rating") or {}).get("average"),
                    "synopsis": clean(s_.get("summary")), "cover": (s_.get("image") or {}).get("original"), "url": s_.get("url")})
    out.sort(key=lambda z: not z["chinese"])
    return {"query": q, "source": "TVMaze", "results": out}


def a_dwiki(p, ip):
    q = prm(p, "q", 80)
    lang = prm(p, "lang", 2, False, "en")
    lang = lang if lang in ("en", "id", "zh") else "en"
    suf = {"en": " Chinese television series", "id": " drama televisi Tiongkok", "zh": " 电视剧"}[lang]
    d = cache(f"dw{lang}{q.lower()}", 900, lambda: get(f"https://{lang}.wikipedia.org/w/api.php?" + urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrsearch": q + suf, "gsrlimit": 10,
        "prop": "pageimages|extracts", "piprop": "thumbnail", "pithumbsize": 300, "exintro": 1,
        "explaintext": 1, "exsentences": 2, "exlimit": 10})))
    pg = (d.get("query") or {}).get("pages", {})
    return {"query": q, "source": f"Wikipedia ({lang})", "results": [
        {"title": x.get("title"), "synopsis": x.get("extract"), "cover": (x.get("thumbnail") or {}).get("source"),
         "url": f"https://{lang}.wikipedia.org/?curid={x.get('pageid')}"} for x in sorted(pg.values(), key=lambda z: z.get("index", 0))]}


def a_dwd(p, ip):
    q = prm(p, "q", 80)
    d = cache("wd" + q.lower(), 900, lambda: get("https://www.wikidata.org/w/api.php?" + urlencode({
        "action": "wbsearchentities", "search": q, "language": "en", "limit": 15, "format": "json"})))
    return {"query": q, "source": "Wikidata", "results": [
        {"title": x.get("label"), "synopsis": x.get("description"), "url": x.get("concepturi")}
        for x in d.get("search", []) if re.search(r"series|drama|film|television|serial|movie", x.get("description", ""), re.I)]}


def a_ditunes(p, ip):
    q = prm(p, "q", 80)
    d = cache("it" + q.lower(), 900, lambda: get("https://itunes.apple.com/search?" + urlencode({
        "term": q, "media": "tvShow", "entity": "tvSeason", "limit": 15})))
    return {"query": q, "source": "iTunes TV", "results": [
        {"title": x.get("collectionName"), "year": (x.get("releaseDate") or "")[:4], "genre": x.get("primaryGenreName"),
         "synopsis": x.get("longDescription") or x.get("shortDescription"),
         "cover": (x.get("artworkUrl100") or "").replace("100x100", "400x400"), "url": x.get("collectionViewUrl")}
        for x in d.get("results", [])]}


def a_dstatus(p, ip):
    t = {"mydramalist": KURY + "love", "mydramalist-cadangan": KURY2 + "love", "tvmaze": "https://api.tvmaze.com/search/shows?q=love",
         "wikipedia": "https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch=love&format=json",
         "wikidata": "https://www.wikidata.org/w/api.php?action=wbsearchentities&search=love&language=en&format=json",
         "itunes": "https://itunes.apple.com/search?term=love&media=tvShow&limit=1",
         "openlibrary": "https://openlibrary.org/search.json?q=love&limit=1"}

    def chk(kv):
        t0 = time.time()
        try:
            get(kv[1], 10)
            ok = True
        except E:
            ok = False
        return {"source": kv[0], "alive": ok, "ms": int((time.time() - t0) * 1000)}
    with ThreadPoolExecutor(7) as ex:
        r = list(ex.map(chk, t.items()))
    return {"checked_at": time.strftime("%Y-%m-%d %H:%M:%S"), "alive": sum(x["alive"] for x in r), "total": len(r), "sources": r}


def a_ghstalk(p, ip):
    u = prm(p, "username", 39).lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", u):
        raise E("Username GitHub tidak valid")
    d = cache("gh" + u.lower(), 600, lambda: get("https://api.github.com/users/" + quote(u), 12))
    try:
        rp = cache("ghr" + u.lower(), 600, lambda: get(f"https://api.github.com/users/{quote(u)}/repos?sort=updated&per_page=5", 12))
    except E:
        rp = []
    return {"username": d.get("login"), "name": d.get("name"), "bio": d.get("bio"), "company": d.get("company"),
            "location": d.get("location"), "website": d.get("blog") or None, "twitter": d.get("twitter_username"),
            "followers": d.get("followers"), "following": d.get("following"), "public_repos": d.get("public_repos"),
            "public_gists": d.get("public_gists"), "created_at": d.get("created_at"), "avatar": d.get("avatar_url"),
            "profile_url": d.get("html_url"), "latest_repos": [{"name": r.get("name"), "stars": r.get("stargazers_count"),
                                                                "language": r.get("language"), "url": r.get("html_url")} for r in rp]}


def pg_of(p):
    x = prm(p, "page", 3, False, "1")
    return max(1, min(10, int(x))) if x.isdigit() else 1


def a_bing(p, ip):
    q, pg = prm(p, "q", 80), pg_of(p)
    s_ = cache(f"bg{q.lower()}{pg}", 900, lambda: page("https://www.bing.com/images/async?" + urlencode(
        {"q": q, "first": (pg - 1) * 35 + 1, "count": 35, "mmasync": 1})))
    out = []
    for m in re.findall(r'\sm="(\{.*?\})"', s_):
        try:
            j = json.loads(html.unescape(m))
        except ValueError:
            continue
        if j.get("murl"):
            out.append({"title": re.sub("[\ue000\ue001]", "", j.get("t", "")), "thumbnail": j.get("turl"), "image": j["murl"], "source": j.get("purl")})
    if not out:
        raise E("Bing tidak mengembalikan gambar (mungkin memblokir sementara). Coba lagi atau pakai img-openverse.", 502)
    return {"query": q, "page": pg, "source": "Bing", "results": out}


def a_openverse(p, ip):
    q, pg = prm(p, "q", 80), pg_of(p)
    d = cache(f"ov{q.lower()}{pg}", 900, lambda: get("https://api.openverse.org/v1/images/?" + urlencode(
        {"q": q, "page_size": 20, "page": pg}), 20))
    return {"query": q, "page": pg, "source": "Openverse", "results": [
        {"title": x.get("title"), "thumbnail": x.get("thumbnail"), "image": x.get("url"), "source": x.get("foreign_landing_url"),
         "creator": x.get("creator"), "license": x.get("license")} for x in d.get("results", [])]}


def brat_png(t, blur):
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageFilter
    except ImportError:
        raise E("format png butuh Pillow: apt install -y python3-pil fonts-dejavu-core", 400)
    import io
    S, pad = 1000, 70
    img = Image.new("RGB", (S, S), "white")
    d = ImageDraw.Draw(img)
    fp = next((f for f in ("/usr/share/fonts/truetype/liberation/LiberationSansNarrow-Regular.ttf",
                           "/usr/share/fonts/truetype/dejavu/DejaVuSansCondensed.ttf",
                           "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf") if os.path.exists(f)), None)
    for fs in range(230, 33, -6):
        f = ImageFont.truetype(fp, fs) if fp else ImageFont.load_default(fs)
        lines, cur = [], ""
        for w in t.split():
            x = (cur + " " + w).strip()
            if d.textlength(x, font=f) <= S - 2 * pad or not cur:
                cur = x
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) * fs * 1.1 <= S - 2 * pad:
            break
    for i, l in enumerate(lines):
        d.text((pad, pad + i * fs * 1.1), l, font=f, fill="black")
    img = img.filter(ImageFilter.GaussianBlur(blur / 100 * 12))
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def a_brat(p, ip):
    t = " ".join(prm(p, "text", 160).split())
    try:
        blur = max(0, min(100, int(float(prm(p, "blur", 6, False, "30") or 30))))
    except ValueError:
        raise E("blur harus angka 0 sampai 100")
    if (prm(p, "format", 4, False, "svg") or "svg").lower() == "png":
        return ("image/png", brat_png(t, blur))
    S, pad = 1000, 70
    for fs in range(230, 33, -6):
        lines = textwrap.wrap(t, max(1, int((S - 2 * pad) / (fs * 0.47)))) or [t]
        if len(lines) * fs * 1.1 <= S - 2 * pad:
            break
    ts = "".join(f'<text x="{pad}" y="{pad + fs * (i * 1.1 + 0.85):.0f}">{html.escape(l)}</text>' for i, l in enumerate(lines))
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="1000" viewBox="0 0 1000 1000"><defs>'
           '<filter id="b" x="-10%" y="-10%" width="120%" height="120%"><feGaussianBlur stdDeviation="' + f"{blur / 100 * 12:.2f}" +
           '"/></filter></defs><rect width="1000" height="1000" fill="#fff"/><g filter="url(#b)" fill="#000" '
           'font-family="Arial Narrow,Liberation Sans Narrow,Arial,Helvetica,sans-serif" font-size="' + str(fs) + '">' + ts + "</g></svg>")
    return ("image/svg+xml", svg.encode())


W_ = lambda k: (lambda p, i: a_weather(p, i, k))
A_ = lambda f: (lambda p, i: a_ai(p, i, f))
ROUTES = {
    "ai-chatgpt": A_("chatgpt"), "ai-qwen": A_("qwen"), "ai-llama": A_("llama"), "ai-mistral": A_("mistral"), "ai-deepseek": A_("deepseek"),
    "cuaca-kota": W_("PPL"), "cuaca-kabupaten": W_("ADM2"), "cuaca-provinsi": W_("ADM1"), "cuaca-negara": W_("PCL"),
    "ip-lookup": a_ip, "ip-domain": a_ipdomain,
    "novel-search": a_novel, "dracin-mdl": a_mdl, "dracin-mdl2": lambda p, i: a_mdl(p, i, KURY2), "dracin-tvmaze": a_tvmaze,
    "dracin-wikipedia": a_dwiki, "dracin-wikidata": a_dwd, "dracin-itunes": a_ditunes, "dracin-status": lambda p, i: cache("ds", 120, lambda: a_dstatus(p, i)),
    "img-bing": a_bing, "img-openverse": a_openverse, "img-commons": a_image, "brat": a_brat,
    "video-youtube": lambda p, i: a_video(p, i, "yt"), "video-tiktok": lambda p, i: a_video(p, i, "tt"),
    "stalk-tiktok": a_tiktok, "stalk-github": a_ghstalk, "stalk-youtube": a_youtube}


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def ip(self):
        return (self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
                or self.client_address[0])

    def out(self, code, body, ct, head=False):
        self.send_response(code)
        for k, v in (("Content-Type", ct), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("Access-Control-Allow-Origin", "*"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def js(self, code, o, head=False):
        self.out(code, json.dumps(o, ensure_ascii=False, indent=2).encode(), "application/json; charset=utf-8", head)

    def go(self, head=False):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self.out(200, open(os.path.join(DIR, "index.html"), "rb").read(), "text/html; charset=utf-8", head)
        if u.path == "/api/_log":
            return self.js(200, {"stats": {**STAT, "uptime": int(time.time() - STAT["t0"])}, "log": list(LOG)[::-1]}, head)
        if not u.path.startswith("/api/"):
            return self.js(404, {"error": "Tidak ditemukan"}, head)
        name, t0, ip = u.path[5:].strip("/"), time.time(), self.ip()
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            ip = "127.0.0.1"
        now = time.time()
        with LK:
            a = [t for t in HITS.get(ip, []) if now - t < 60]
            a.append(now)
            HITS[ip] = a
            if len(HITS) > 3000:
                HITS.clear()
        code, res = 200, None
        try:
            if len(a) > 60:
                raise E("Rate limit: maks 60 request/menit", 429)
            if name not in ROUTES:
                raise E("Endpoint tidak ada. Lihat dokumentasi.", 404)
            res = ROUTES[name](parse_qs(u.query, max_num_fields=15), ip)
        except E as e:
            code, res = e.c, {"error": str(e)}
        except Exception as e:
            sys.stderr.write(f"[err] {name}: {e!r}\n")
            code, res = 500, {"error": "Kesalahan internal"}
        with LK:
            STAT["total"] += 1
            STAT["ok" if code < 400 else "err"] += 1
            LOG.append({"t": time.strftime("%H:%M:%S"), "path": ("/api/" + name + ("?" + u.query if u.query else ""))[:70],
                        "code": code, "ms": int((time.time() - t0) * 1000)})
        if isinstance(res, tuple):
            return self.out(code, res[1], res[0], head)
        self.js(code, {"status": code, **res}, head)

    def do_GET(self):
        self.go()

    def do_HEAD(self):
        self.go(True)


if __name__ == "__main__":
    try:
        s = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    except OSError as e:
        sys.exit(f"Port {PORT} gagal dibuka: {e}\nCoba: python3 server.py 8081")
    print(f"\n  Manta Api jalan di http://localhost:{PORT}\n  Publik: cloudflared tunnel --url http://localhost:{PORT}\n  Ctrl+C untuk berhenti\n")
    try:
        s.serve_forever()
    except KeyboardInterrupt:
        pass
