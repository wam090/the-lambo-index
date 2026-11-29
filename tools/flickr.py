#!/usr/bin/env python3
"""Fill photo gaps from Flickr with Creative Commons photos.

Wikimedia Commons has no free photo of some cars, while Flickr often has several. This tool
searches flickr.com's public search page (no API key needed), keeps only Creative Commons or
public-domain photos whose title or description names the car, and writes them with author,
licence and links to data/flickr.json. build.py adds them after a car's Commons photos.
Visual review works as for Commons: add a photo's "t" ("flickr:<id>") to drop or hero in
data/heroes.json.

Usage: python3 tools/flickr.py [--only id,id] [--all-gaps] [--min 4] [--embed]
  --only      search these car ids
  --all-gaps  search every car with fewer than --min Commons photos (default 4)
  --embed     for cars with no free photo at all: also accept all-rights-reserved photos whose
              owners allow sharing on Flickr ("canShare"). Flickr's terms let such photos be
              embedded elsewhere with a credit and a link back to their Flickr page, which the
              site gives. They are labelled "All rights reserved", never as freely licensed.
              Embed results are only candidates: they go to flickr_embed_candidates.json (not read
              by the build). Review them with review_sheet.py, then copy the chosen ones into
              data/nonfree_images.json with honest credits (press photos credited to their maker).
"""
import argparse, json, os, re, ssl, sys, time, unicodedata, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from catalog import CARS
from images import BAD

UA = "Mozilla/5.0 (X11; Linux x86_64) TheLamboIndexBuilder/1.0 (personal non-commercial index)"
CA = "/root/.ccr/ca-bundle.crt"
SPACING = 2.0          # seconds between requests
PER_CAR = 8            # photos kept per car
OUT = os.path.join(ROOT, "data", "flickr.json")

# Flickr licence ids. NC licences are fine for this non-commercial site (see README).
LICENCES = {
    1: ("CC BY-NC-SA 2.0", "https://creativecommons.org/licenses/by-nc-sa/2.0/"),
    2: ("CC BY-NC 2.0", "https://creativecommons.org/licenses/by-nc/2.0/"),
    3: ("CC BY-NC-ND 2.0", "https://creativecommons.org/licenses/by-nc-nd/2.0/"),
    4: ("CC BY 2.0", "https://creativecommons.org/licenses/by/2.0/"),
    5: ("CC BY-SA 2.0", "https://creativecommons.org/licenses/by-sa/2.0/"),
    6: ("CC BY-ND 2.0", "https://creativecommons.org/licenses/by-nd/2.0/"),
    7: ("No known copyright restrictions", "https://www.flickr.com/commons/usage/"),
    8: ("United States Government Work", "https://www.usa.gov/copyright"),
    9: ("CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"),
    10: ("Public Domain Mark 1.0", "https://creativecommons.org/publicdomain/mark/1.0/"),
    11: ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/"),
    12: ("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/"),
    13: ("CC BY-ND 4.0", "https://creativecommons.org/licenses/by-nd/4.0/"),
    14: ("CC BY-NC 4.0", "https://creativecommons.org/licenses/by-nc/4.0/"),
    15: ("CC BY-NC-SA 4.0", "https://creativecommons.org/licenses/by-nc-sa/4.0/"),
    16: ("CC BY-NC-ND 4.0", "https://creativecommons.org/licenses/by-nc-nd/4.0/"),
}
# Free licences rank above non-commercial ones, which rank above no-derivatives ones.
RANK = {9: 0, 10: 0, 7: 0, 8: 0, 4: 1, 11: 1, 5: 1, 12: 1, 2: 2, 14: 2, 1: 2, 15: 2, 6: 3, 13: 3, 3: 4, 16: 4}

# What to search for, and the words a title or description must contain (any one pattern).
# Cars not listed fall back to "Lamborghini <name>" and their distinctive name words.
QUERIES = {
    "350-gts": (["Lamborghini 350 GTS", "Lamborghini 350 GT spider", "Lamborghini 350 GT convertible"],
                r"350 ?GTS|350 ?GT (?:spider|spyder|convertible|cabrio)"),
    "jarama-s": (["Lamborghini Jarama S", "Lamborghini Jarama GTS", "Lamborghini Jarama 400 GTS"],
                 r"Jarama[ -]?(?:400 ?)?GTS|Jarama S\b"),
    "urraco-p200": (["Lamborghini Urraco P200"], r"P ?200"),
    "lm001": (["Lamborghini LM001", "Lamborghini LM 001"], r"LM ?0?01\b"),   # title only: see TITLE_ONLY
    "p147-gandini": (["Lamborghini P147", "Lamborghini P 147", "Lamborghini P147 Gandini", "Gandini P147"],
                     r"\bP ?147\b"),
    "lma002": (["Lamborghini LMA002", "Lamborghini LMA 002", "Lamborghini LMA"], r"LMA"),
    "countach-qvx": (["Lamborghini QVX", "Countach QVX", "Spice QVX Group C"], r"QVX"),
    "portofino": (["Lamborghini Portofino concept", "Chrysler Lamborghini Portofino", "Chrysler Portofino concept",
                   "Chrysler Portofino 1987", "Walter P. Chrysler Museum Portofino"], r"Portofino"),
    "diablo-se30": (["Lamborghini Diablo SE30", "Lamborghini Diablo SE 30"], r"SE ?30"),
    "diablo-se30-jota": (["Lamborghini Diablo SE30 Jota", "Lamborghini Diablo Jota"], r"Jota"),
    "diablo-vt-60-se": (["Lamborghini Diablo 6.0 SE", "Lamborghini Diablo VT 6.0 SE", "Diablo Oro Elios",
                         "Diablo Marrone Eklipsis"], r"6\.0 ?SE|Oro Elios|Eklipsis|Eclipsis"),
    "murcielago-lp650": (["Lamborghini Murcielago LP650-4 Roadster", "Lamborghini LP650-4"], r"LP ?650"),
    "murcielago-rsv": (["Lamborghini Murcielago R-SV", "Lamborghini Murcielago RSV GT1", "Murcielago R-SV GT1"],
                       r"R-?SV"),
    "aventador-50": (["Lamborghini Aventador 50 Anniversario", "Lamborghini Aventador LP720-4",
                      "Aventador LP 720-4 50"], r"Anniversario|LP ?720"),
    "urus-st-x": (["Lamborghini Urus ST-X", "Lamborghini Urus STX", "Urus ST-X Concept", "Urus ST-X Vallelunga"],
                  r"ST-?X"),
    "huracan-gt3-evo": (["Lamborghini Huracan GT3 Evo", "Lamborghini Huracan GT3 Evo2", "Huracan GT3 EVO 2"],
                        r"GT3 ?EVO"),
    "sc20": (["Lamborghini SC20", "Lamborghini SC 20", "SC20 Squadra Corse", "Lamborghini SC20 barchetta"], r"SC ?20"),
    "invencible": (["Lamborghini Invencible", "Invencible one-off"], r"Invencible"),
    "autentica": (["Lamborghini Autentica", "Lamborghini Auténtica", "Autentica one-off"], r"Aut[eé]ntica"),
    "huracan-stj": (["Lamborghini Huracan STJ", "Huracán STJ"], r"STJ"),
    "fenomeno-roadster": (["Lamborghini Fenomeno Roadster"], r"Fenomeno Roadster"),
    "urus-se-performante": (["Lamborghini Urus SE Performante"], r"SE Performante"),
    "revuelto-sv": (["Lamborghini Revuelto SV"], r"Revuelto SV|Revuelto Super ?veloce"),
}

# Cars whose pattern must be in the photo's title, not its description, and title words that rule a
# photo out: LM002 descriptions often tell the LM001's story (all 8 lm001 candidates were LM002s,
# Photo_v0.3, 2026-11-25).
TITLE_ONLY = {"lm001": re.compile(r"\bLMA? ?0?02\b", re.I)}

# Accounts whose licences cannot be relied on: scans of printed promotional cards, re-uploaded
# Lamborghini press photos, LEGO models. Skipped on every run.
BLOCKED = {"autohistorian", "druidabruxux", "lancastervanderbilt", "lancaster vanderbilt",
           "50523210@n08",   # re-posted catalogue photos (Cyber_v0.4, 2026-11-16)
           "kyter", "27862041@n07", "darylchapman", "26982917@n02",            # written no-use
           "raphael_belly_photography", "50105406@n02",                         # notices (user, 2026-11-22)
           "93207294@n04", "45701009@n00", "157290793@n07",   # Perico001, Marzal, Lokale Blicke (Cyber)
           "carphotosbyrichard", "28826708@n03",   # ask-first notice; erdero: always-like-to-know
           "erdero", "12309043@n05",               # notice (Manager, 2026-11-25, user rule 2026-11-22 A)
           "getpalmd", "28333717@n05",             # media account (Cyber, 2026-11-25)
           "vandroid", "45135721@n07", "pedrosouzamg",   # scans of prints; game screenshots
           "jalopnik", "autowp.ru", "55699535@n00", "131790341@n03",   # media and re-posting (2026-11-29)
           "palmer8", "8593589@n08"}               # mixed account with commissioned work (Cyber, 2026-11-26)
TOY = re.compile(r"\blego\b|\b7\d{4}\b|speed champions|technic|brick|minifig|\bmoc\b", re.I)

# Extra search terms per car from a Scout photo hunt (written by tools/scout_import.py hunt, which
# validates them). Checked again here; the match pattern above still decides which photos count.
TERM_RE = re.compile(r"[^\W_][\w .'-]{2,59}")     # same as scout_import.TERM_RE
_q = os.path.join(ROOT, "data", "flickr_queries.json")
EXTRA_QUERIES = {cid: [t for t in terms if isinstance(t, str) and TERM_RE.fullmatch(t)][:8]
                 for cid, terms in (json.load(open(_q, encoding="utf-8")) if os.path.exists(_q) else {}).items()}

_last = [0.0]


def fold(s):
    return unicodedata.normalize("NFD", s or "").encode("ascii", "ignore").decode()


def fetch(url, tries=4):
    for i in range(tries):
        wait = SPACING - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            ctx = ssl.create_default_context(cafile=CA) if os.path.exists(CA) else None
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=40, context=ctx) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            print(f"  ! {e} ({url[:80]})", file=sys.stderr)
            time.sleep(5 * (i + 1))
    return ""


def model_export(html):
    """The JSON object Flickr embeds after 'modelExport:' in its search page."""
    i = html.find("modelExport:")
    if i < 0:
        return None
    j, depth, in_str, esc = html.find("{", i), 0, False, False
    for k in range(j, len(html)):
        c = html[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(html[j:k + 1])
    return None


def search(text, any_licence=False):
    """Photos for a search: [] when there are none, None when the page could not be read."""
    url = "https://www.flickr.com/search/?text=" + urllib.parse.quote(text)
    if not any_licence:
        url += "&license=" + urllib.parse.quote(",".join(str(k) for k in LICENCES))
    m = model_export(fetch(url))
    if m is None:
        return None
    try:
        rows = m["main"]["search-photos-lite-models"][0]["data"]["photos"]["data"]["_data"]
    except (TypeError, KeyError, IndexError):
        return []
    return [r.get("data", r) for r in rows if r]


def record(p):
    sizes = []
    for v in p.get("sizes", {}).get("data", {}).values():
        d = v.get("data", v)
        if d.get("width", 0) >= 320 and d.get("displayUrl"):
            sizes.append([d["width"], d["height"], "https:" + d["displayUrl"]])
    sizes.sort()
    if not sizes:
        return None
    owner = p.get("pathAlias") or p.get("ownerNsid")
    lic, lic_url = LICENCES.get(p["license"], ("All rights reserved", ""))
    w, h, _ = sizes[-1]
    return {"t": f"flickr:{p['id']}", "src": "flickr", "title": p.get("title", ""),
            "a": p.get("realname") or p.get("username") or "Flickr user",
            "p": f"https://www.flickr.com/photos/{owner}/{p['id']}/", "l": lic, "lu": lic_url,
            "w": w, "ht": h, "sz": [[sw, u] for sw, sh, u in sizes]}


def can_share(page):
    """True when the photo's owner lets others share (embed) it: Flickr's own permission setting."""
    return '"canShare":true' in fetch(page).replace(" ", "")


def find(car, embed=False):
    queries, pattern = QUERIES.get(car["id"], (None, None))
    if not queries:
        queries = ["Lamborghini " + fold(car["name"])]
        words = [re.escape(w) for w in fold(car["name"]).split() if len(w) > 2]
        pattern = r"\b(?:" + "|".join(words) + r")\b" if words else ""
    want = re.compile(pattern, re.I) if pattern else None
    found = {}
    for q in queries + [t for t in EXTRA_QUERIES.get(car["id"], []) if t not in queries]:
        rows = search(q, any_licence=embed)
        if rows is None:   # rate limit or network: keep the photos we already have
            return None
        for p in rows:
            who = {str(p.get(k, "")).lower() for k in ("pathAlias", "username", "ownerNsid", "realname")}
            ok_licence = p.get("license") in LICENCES or (embed and p.get("license") == 0)
            if not ok_licence or p.get("id") in found or who & BLOCKED:
                continue
            text = fold(p.get("title", "") + " " + p.get("description", ""))
            title_only = TITLE_ONLY.get(car["id"])
            if title_only and (title_only.search(fold(p.get("title", "")))
                               or (want and not want.search(fold(p.get("title", ""))))):
                continue
            if (want and not want.search(text)) or BAD.search(p.get("title", "")) or TOY.search(text):
                continue
            if "lamborghini" not in text.lower() and car["id"] != "portofino":
                continue
            rec = record(p)
            if rec and p.get("license") == 0:
                rec["emb"] = 1     # all rights reserved: used only with the owner's sharing permission
            if rec and rec["w"] >= 800:
                rec["_rank"] = (RANK.get(p["license"], 5), -min(p.get("faveCount", 0), 50))
                found[p["id"]] = rec
    best = sorted(found.values(), key=lambda r: r["_rank"])
    if embed:   # check the sharing permission of each photo we would keep (one request each)
        best = [r for r in best[:PER_CAR * 2] if not r.get("emb") or can_share(r["p"])]
    best = best[:PER_CAR]
    for r in best:
        r.pop("_rank")
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--all-gaps", action="store_true")
    ap.add_argument("--min", type=int, default=4)
    ap.add_argument("--embed", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    out = args.out or ("flickr_embed_candidates.json" if args.embed else OUT)
    data = json.load(open(out, encoding="utf-8")) if os.path.exists(out) else {}
    ids = [s for s in args.only.split(",") if s]
    if args.all_gaps:
        commons = json.load(open(os.path.join(ROOT, "data", "images.json"), encoding="utf-8"))
        ids += [c["id"] for c in CARS if len(commons.get(c["id"], {}).get("images", [])) < args.min]
    cars = [c for c in CARS if c["id"] in set(ids)]
    if not cars:
        sys.exit("nothing to do: pass --only id,id or --all-gaps")
    for c in cars:
        imgs = find(c, embed=args.embed)
        if imgs is None:
            kept = len(data.get(c["id"], {}).get("images", []))
            print(f"{c['id']:28} search failed; kept its {kept} photos (re-run later)", file=sys.stderr)
            continue
        before = {i["t"] for i in data.get(c["id"], {}).get("images", [])}
        after = {i["t"] for i in imgs}
        data[c["id"]] = {"images": imgs}
        print(f"{c['id']:28} {len(imgs)} photos"
              + "".join(f"  {k}: {' '.join(sorted(v))}" for k, v in (("new", after - before), ("gone", before - after)) if v))
        with open(out, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(data.items())), f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
