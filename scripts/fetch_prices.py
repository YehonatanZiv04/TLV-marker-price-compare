"""
Downloads official supermarket price files (Israel's Price Transparency Law)
for Tel Aviv branches, and builds data/prices.json for the website.

Run:  python scripts/fetch_prices.py
"""
import gzip, json, re, statistics, sys, time, zipfile, io, html
import urllib.request, urllib.parse
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "raw"          # downloaded files (cache)
OUT = ROOT / "data" / "prices.json"
TLV_CITY_CODE = "5000"      # official city code of Tel Aviv-Yafo
RAW.mkdir(exist_ok=True)
OUT.parent.mkdir(exist_ok=True)


def get(url, timeout=90, tries=4):
    """Download a URL, retrying a few times if the server is slow."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(3 * (attempt + 1))


def cached(name, url, fetch=None):
    """Download once per day; reuse the file if it's already in raw/."""
    p = RAW / name
    if not p.exists():
        p.write_bytes(fetch() if fetch else get(url))
        time.sleep(0.3)
    return p.read_bytes()


def to_xml(data):
    """Files come gzipped/zipped and in UTF-8 or UTF-16 — normalize to an XML tree."""
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    elif data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(z.namelist()[0])
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16")
    else:
        text = data.decode("utf-8-sig", errors="replace")
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    return ET.fromstring(text)


def field(el, *names):
    """Case-insensitive child lookup (chains spell tags differently)."""
    want = {n.lower() for n in names}
    for c in el:
        if c.tag.lower() in want:
            return (c.text or "").strip()
    return ""


def is_tlv_text(text):
    return "תל אביב" in text or 'ת"א' in text


def tlv_stores(root, extra_ids=()):
    """Tel Aviv branches: by city code, by city/branch name, or listed by hand
    (some chains, like Yochananof, leave the city field empty)."""
    out = []
    for s in root.iter():
        if s.tag.lower() != "store":
            continue
        city, sid = field(s, "City"), field(s, "StoreID")
        if city == TLV_CITY_CODE or is_tlv_text(city) or is_tlv_text(field(s, "StoreName")) or sid in extra_ids:
            name = re.sub(r"\s+", " ", field(s, "StoreName"))
            out.append({"id": field(s, "StoreID").lstrip("0") or "0",
                        "name": name, "address": field(s, "Address")})
    return out


def parse_prices(root):
    items = {}
    for it in root.iter():
        if it.tag.lower() != "item":
            continue
        code = field(it, "ItemCode")
        if field(it, "ItemType") == "0" or len(code) < 7:
            continue  # store-internal codes (e.g. loose vegetables) can't be matched across chains
        try:
            price = float(field(it, "ItemPrice"))
        except ValueError:
            continue
        if price <= 0:
            continue
        items[code.lstrip("0")] = {
            "name": re.sub(r"\s+", " ", field(it, "ItemName")),
            "maker": field(it, "ManufactureName", "ManufacturerName"),  # the law's files spell it "Manufacture"
            "qty": field(it, "Quantity"),
            "unit": field(it, "UnitQty", "UnitOfMeasure"),
            "price": price,
        }
    return items


# ---------------- Shufersal ----------------
def shufersal():
    base = "https://prices.shufersal.co.il/FileObject/UpdateCategory"
    def links(cat, store):
        page = get(f"{base}?catID={cat}&storeId={store}").decode("utf-8", "replace")
        return [html.unescape(u) for u in re.findall(r'https://pricesprodpublic[^"]+', page)]
    stores = tlv_stores(to_xml(get(links(5, 0)[0])))
    stores = [s for s in stores if not s["name"].startswith("BE")]  # BE = pharmacies
    result = {}
    for s in stores:
        try:
            urls = links(2, s["id"])  # catID 2 = PriceFull
            if not urls:
                print("  no price file:", s["name"]); continue
            fname = re.search(r"/([^/?]+\.gz)", urls[0]).group(1)
            result[s["id"]] = parse_prices(to_xml(cached(fname, urls[0])))
        except Exception as e:
            print(f"  skipped {s['name']}: {e}"); continue
        print(f"  שופרסל {s['name']}: {len(result[s['id']])} items")
    return stores, result


# ---------------- Carrefour ----------------
def carrefour():
    page = get("https://prices.carrefour.co.il/").decode("utf-8", "replace")
    path = re.search(r"const path = '(\d+)'", page).group(1)
    files = json.loads(re.search(r"const files = (\[.*?\]);?\n", page).group(1))
    names = [f["name"] for f in files]
    base = f"https://prices.carrefour.co.il/{path}/"
    stores_file = next(n for n in names if n.startswith("Stores"))
    stores = tlv_stores(to_xml(cached(stores_file, base + stores_file)))
    result = {}
    for s in stores:
        sid = s["id"].zfill(3)
        cands = sorted(n for n in names if n.startswith("PriceFull") and n.split("-")[2] == sid)
        if not cands:
            print("  no price file:", s["name"]); continue
        result[s["id"]] = parse_prices(to_xml(cached(cands[-1], base + cands[-1])))
        print(f"  קרפור {s['name']}: {len(result[s['id']])} items")
    return stores, result


# ---------------- publishedprices.co.il (Rami Levy, Yochananof, Tiv Taam, Osher Ad) ----------------
# These chains share one portal. Each chain has a public username with an empty password.
PP = "https://url.publishedprices.co.il"


def publishedprices(username, label, extra_ids=()):
    import http.cookiejar
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]

    def req(path, data=None, tries=4):
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        for attempt in range(tries):
            try:
                with opener.open(PP + path, body, timeout=120) as r:
                    return r.read()
            except Exception:
                if attempt == tries - 1:
                    raise
                time.sleep(3 * (attempt + 1))

    def token(page):
        return re.search(rb'name="csrftoken" content="([^"]+)"', page).group(1).decode()

    def list_files(search):
        tok = token(req("/file"))
        res = json.loads(req("/file/json/dir", {"sEcho": 1, "iDisplayStart": 0, "iDisplayLength": 100000,
                                                "sSearch": search, "cd": "/", "csrftoken": tok}))
        return [f["name"] for f in res.get("aaData", [])]

    # Log in (public account, no password)
    req("/login/user", {"username": username, "password": "", "csrftoken": token(req("/login"))})

    store_files = sorted(list_files("Stores"))
    if not store_files:
        raise RuntimeError("login failed or no store file found")
    latest_stores = store_files[-1]
    stores = tlv_stores(to_xml(cached(latest_stores, None, lambda: req("/file/d/" + latest_stores))), extra_ids)

    price_files = list_files("PriceFull")
    result = {}
    for s in stores:
        sid = s["id"].zfill(3)
        cands = sorted(n for n in price_files if n.split("-")[2] == sid)
        if not cands:
            print("  no price file:", s["name"]); continue
        try:
            name = cands[-1]
            result[s["id"]] = parse_prices(to_xml(cached(name, None, lambda: req("/file/d/" + name))))
            print(f"  {label} {s['name']}: {len(result[s['id']])} items")
        except Exception as e:
            print(f"  skipped {s['name']}: {e}")
    return stores, result


CHAINS = [
    ("shufersal", "שופרסל", shufersal),
    ("carrefour", "קרפור", carrefour),
    ("ramilevy", "רמי לוי", lambda: publishedprices("RamiLevi", "רמי לוי")),
    # Yochananof has no city codes; 027 = Yad Eliyahu (Yigal Alon 57), 032 = Ben Zvi
    ("yochananof", "יוחננוף", lambda: publishedprices("yohananof", "יוחננוף", {"027", "032"})),
    ("tivtaam", "טיב טעם", lambda: publishedprices("TivTaam", "טיב טעם")),
    ("osherad", "אושר עד", lambda: publishedprices("osherad", "אושר עד")),
]


def download():
    """Step 1: download every chain and save the parsed prices to raw/parsed-<date>.json."""
    chains, prices, info = [], {}, {}
    for key, heb, fn in CHAINS:
        print(f"== {heb}")
        try:
            stores, by_branch = fn()
        except Exception as e:
            print(f"  FAILED: {e}"); continue
        stores = [s for s in stores if s["id"] in by_branch]
        chains.append({"key": key, "name": heb, "branches": stores})
        prices[key] = {}
        for bid, items in by_branch.items():
            prices[key][bid] = {code: it["price"] for code, it in items.items()}
            for code, it in items.items():
                rec = info.setdefault(code, {"n": it["name"], "m": ""})
                if not rec["m"]:
                    rec["m"] = clean_maker(it["maker"])   # first real manufacturer name any chain gives
    parsed = {"updated": date.today().isoformat(), "chains": chains, "info": info, "prices": prices}
    path = RAW / f"parsed-{parsed['updated']}.json"
    path.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
    cleanup(keep=path)
    return parsed


KEEP_HOURS = 24


def cleanup(keep):
    """Delete downloads older than KEEP_HOURS from raw/, so the folder doesn't grow every day.
    Runs only after a successful download, and never deletes the newest parsed file
    (that's what --build-only uses)."""
    cutoff = time.time() - KEEP_HOURS * 3600
    removed = freed = 0
    for f in RAW.iterdir():
        if f.is_file() and f != keep and f.stat().st_mtime < cutoff:
            freed += f.stat().st_size
            f.unlink()
            removed += 1
    if removed:
        print(f"Cleanup: deleted {removed} old files from raw/ ({freed // (1024 * 1024)} MB)")


def clean_maker(m):
    m = re.sub(r"\s+", " ", m or "").strip()
    return "" if m in ("", "-", "0", "לא ידוע", "unknown") else m


def build(parsed):
    """Step 2: turn the parsed prices into the small file the website loads.

    Format of each product:  [barcode, name, makerIndex, [chainEntry, chainEntry, ...]]
    Each chainEntry:          [chainIndex, usualPrice, diffs, available]
      diffs     = [branchIndex, price, branchIndex, price, ...] for branches whose price
                  differs from the usual one (often empty)
      available = a bitmask: bit i is 1 if branch i sells the product
                  (left out when every branch sells it)
    Branch indexes are positions in that chain's "branches" list.
    """
    chains, prices, info = parsed["chains"], parsed["prices"], parsed["info"]

    table = {}  # barcode -> chainIndex -> {branchIndex: price}
    for ci, ch in enumerate(chains):
        for bi, br in enumerate(ch["branches"]):
            for code, price in prices[ch["key"]][br["id"]].items():
                table.setdefault(code, {}).setdefault(ci, {})[bi] = price

    makers, maker_idx, products = [], {}, []
    for code, by_chain in table.items():
        if len(by_chain) < 2:        # only keep items we can actually compare
            continue
        m = clean_maker(info[code]["m"])
        if m not in maker_idx:
            maker_idx[m] = len(makers); makers.append(m)
        entries = []
        for ci, by_branch in sorted(by_chain.items()):
            usual = statistics.mode(by_branch.values())
            diffs = [x for bi, p in sorted(by_branch.items()) if p != usual for x in (bi, p)]
            entry = [ci, usual, diffs]
            n = len(chains[ci]["branches"])
            if len(by_branch) < n:
                entry.append(sum(1 << bi for bi in by_branch))
            elif not diffs:
                entry.pop()          # nothing to say beyond the usual price
            entries.append(entry)
        products.append([code, info[code]["n"], maker_idx[m], entries])
    products.sort(key=lambda r: r[1])

    OUT.write_text(json.dumps({"version": 2, "updated": parsed["updated"], "chains": chains,
                               "makers": makers, "products": products},
                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    size = OUT.stat().st_size
    gz = len(gzip.compress(OUT.read_bytes(), 9))
    print(f"\nSaved {len(products)} comparable products → {OUT}")
    print(f"Size: {size // 1024} KB ({gz // 1024} KB when compressed by the web server)")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--build-only" in sys.argv:
        # Rebuild the website file from the last download, without downloading again
        latest = sorted(RAW.glob("parsed-*.json"))[-1]
        print("Using", latest.name)
        build(json.loads(latest.read_text(encoding="utf-8")))
    else:
        build(download())
