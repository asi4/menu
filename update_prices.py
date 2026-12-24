"""
עדכון מחירים מרמי לוי לאפליקציית "התפריט שלי".

לפי חוק שקיפות המחירים, רמי לוי מפרסם קובצי מחירים פתוחים באתר publishedprices
(משתמש RamiLevi, בלי סיסמה). הסקריפט:
  1. מתחבר לאתר ומוצא את קובץ המחירים המלא (PriceFull) העדכני של הסניף שבחרת.
  2. מתאים כל מצרך באפליקציה למוצר בקובץ, לפי מילות המפתח ב־scripts/price_map.json.
  3. כותב prices.json (שהאפליקציה טוענת) ו־prices_report.md (דוח התאמות לבדיקה).

הגדרה: במאגר ב־GitHub, Settings > Secrets and variables > Actions > Variables,
מוסיפים משתנה STORE_FILTER עם שם העיר או הסניף (למשל: מודיעין). בלי משתנה, נבחר הסניף הראשון.
"""
import gzip, io, json, math, os, re, sys, datetime
import xml.etree.ElementTree as ET
import requests

BASE = "https://url.publishedprices.co.il"
USER = "RamiLevi"
CHAIN = "7290058140886"
HERE = os.path.dirname(os.path.abspath(__file__))
# שורש המאגר: התיקייה שבה נמצא index.html (הסקריפט יכול לשבת בשורש או בתיקייה scripts)
ROOT = HERE if os.path.exists(os.path.join(HERE, "index.html")) else os.path.dirname(HERE)
def map_path():
    for p in [os.path.join(HERE, "price_map.json"), os.path.join(ROOT, "price_map.json"), os.path.join(ROOT, "scripts", "price_map.json")]:
        if os.path.exists(p): return p
    sys.exit("לא נמצא הקובץ price_map.json")

def log(*a): print(*a, flush=True)

def csrf(html):
    m = re.search(r'name="csrftoken"\s+content="([^"]+)"', html) or re.search(r'csrftoken"\s*value="([^"]+)"', html)
    return m.group(1) if m else ""

def session():
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0 (menu-app price updater)"
    r = s.get(f"{BASE}/login", timeout=60); r.raise_for_status()
    tok = csrf(r.text)
    r = s.post(f"{BASE}/login/user", data={"username": USER, "password": "", "csrftoken": tok, "Submit": "Sign in"}, timeout=60)
    r.raise_for_status()
    r = s.get(f"{BASE}/file", timeout=60); r.raise_for_status()
    s.tok = csrf(r.text) or tok
    return s

def list_files(s, search=""):
    data = {"sEcho": 1, "iColumns": 5, "sColumns": ",,,,", "iDisplayStart": 0, "iDisplayLength": 100000,
            "mDataProp_0": "fname", "sSearch": search, "cd": "/", "csrftoken": s.tok}
    r = s.post(f"{BASE}/file/json/dir", data=data, timeout=120); r.raise_for_status()
    rows = r.json().get("aaData", [])
    return [row.get("fname") or row.get("name") for row in rows if (row.get("fname") or row.get("name"))]

def download(s, name):
    r = s.get(f"{BASE}/file/d/{name}", timeout=300); r.raise_for_status()
    b = r.content
    if name.endswith(".gz") or b[:2] == b"\x1f\x8b": b = gzip.decompress(b)
    return b

def pick_store(s):
    flt = (os.environ.get("STORE_FILTER") or "").strip()
    stores = sorted([f for f in list_files(s, "Stores") if CHAIN in f])
    if not stores: return None, "?"
    root = ET.fromstring(download(s, stores[-1]))
    best = None
    for st in root.iter():
        if st.tag.lower() != "store": continue
        sid = (st.findtext("StoreId") or st.findtext("StoreID") or "").strip()
        name = (st.findtext("StoreName") or "").strip(); city = (st.findtext("City") or "").strip()
        if not sid: continue
        if not flt or flt in name or flt in city:
            best = (int(sid), f"{name} {city}".strip()); break
    return best if best else (None, "?")

UNIT_RE = [("g", r"גרם|גר|ג'"), ("kg", r'קילו|ק"ג|קג'), ("ml", r'מ"ל|מל|מיליליטר'), ("l", r"ליטר"), ("u", r"יחידה|יח'|יח")]
def item_base(it, want):
    """מחזיר (כמות ביחידה של האפליקציה, מחיר) למוצר, או None אם היחידות לא מתאימות."""
    price = float(it.get("ItemPrice") or 0)
    if price <= 0: return None
    weighted = (it.get("bIsWeighted") or "0").strip() == "1"
    uq = (it.get("UnitQty") or "") + " " + (it.get("UnitOfMeasure") or "")
    try: qty = float((it.get("Quantity") or "0").replace(",", "."))
    except ValueError: qty = 0
    kind = next((k for k, rx in UNIT_RE if re.search(rx, uq)), None)
    if weighted: kind, qty = "kg", 1
    if not kind or qty <= 0: return None
    if kind == "kg": kind, qty = "g", qty * 1000
    if kind == "l": kind, qty = "ml", qty * 1000
    if kind == "g" and qty < 5: qty *= 1000  # קבצים שבהם 0.5 משמעו חצי קילו
    if want == "u" and kind != "u":
        return (1, price)  # מוצר ארוז (פחית, צנצנת, צרור) נחשב יחידה אחת
    if kind != want: return None
    return (qty, price)

def norm(t): return re.sub(r'["\'״׳]', "", t or "")

def main():
    cmap = json.load(open(map_path(), encoding="utf-8"))
    s = session(); log("התחברות הצליחה")
    store, store_name = pick_store(s); log("סניף:", store, store_name)
    files = sorted([f for f in list_files(s, "PriceFull") if CHAIN in f and (store is None or f"-{store:03d}-" in f)])
    if not files: sys.exit("לא נמצא קובץ PriceFull לסניף")
    log("קובץ:", files[-1])
    root = ET.fromstring(download(s, files[-1]))
    items = [{c.tag: (c.text or "").strip() for c in el} for el in root.iter() if el.tag.lower() == "item"]
    log("מוצרים בקובץ:", len(items))
    out, report = {}, ["| מצרך | מוצר שנבחר | גודל | מחיר לאריזה באפליקציה |", "|---|---|---|---|"]
    for cid, m in cmap.items():
        if m.get("staple"): continue
        best = None
        for it in items:
            name = norm(it.get("ItemName", ""))
            if not any(all(norm(w) in name for w in alt) for alt in m["q"]): continue
            b = item_base(it, m["unit"])
            if not b: continue
            qty, price = b; unit_price = price / qty
            ratio = qty / m["pack"] if m["pack"] else 1
            penalty = abs(math.log(ratio)) if ratio > 0 else 9
            if penalty > 1.4: continue  # גודל רחוק מדי מהאריזה באפליקציה
            score = unit_price * (1 + 0.15 * penalty)
            if not best or score < best[0]: best = (score, it, qty, unit_price)
        if best:
            _, it, qty, up = best
            p = round(up * m["pack"], 1)
            out[cid] = {"price": p, "product": it.get("ItemName", ""), "size": qty}
            report.append(f"| {m['name']} | {it.get('ItemName','')} | {qty:g} | ₪{p} |")
        else:
            report.append(f"| {m['name']} | לא נמצא | | נשאר משוער |")
    data = {"updated": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%MZ"), "store": store_name, "items": out}
    json.dump(data, open(os.path.join(ROOT, "prices.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    open(os.path.join(ROOT, "prices_report.md"), "w", encoding="utf-8").write(
        f"# דוח מחירים מרמי לוי\n\nסניף: {store_name}  \nעודכן: {data['updated']}  \nנמצאו {len(out)} מצרכים.\n\n" + "\n".join(report) + "\n")
    log("נכתבו מחירים ל־", len(out), "מצרכים")

if __name__ == "__main__":
    main()
