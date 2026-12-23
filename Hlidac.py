import json, os, re, smtplib
from email.message import EmailMessage
from concurrent.futures import ThreadPoolExecutor
import requests
from bs4 import BeautifulSoup

# === NASTAVENÍ HLÍDAČE ===
CONFIG = {
    "rubrika": "elektro",    # "elektro", "pc", "mobil", "nabytek", "vse" atd.
    "hledat": "",            # klíčové slovo nebo ""
    "cena_od": 0,
    "cena_do": 10000,
    "zdarma": False,         # True = jen zdarma
    "bez_prahy": True        # True = skrýt Prahu
}

RUBRIKY = ("knihy", "elektro", "pc", "mobil", "nabytek", "dum", "deti", "obleceni", "sport", "auto", "hudba", "foto", "ostatni")
BLACKLIST = ("koupím", "koupim", "sháním", "shanim", "poptávám", "poptavam", "odvezu", "vykoupím", "vykup")
SEEN_FILE = "seen.json"

def fetch_sub(sub):
    items = []
    try:
        r = requests.get(f"https://{sub}.bazos.cz/", headers={"User-Agent": "Mozilla/5.0"}, timeout=10, params={
            "hledat": CONFIG["hledat"], "rubriky": sub,
            "cenaod": CONFIG["cena_od"], "cenado": CONFIG["cena_do"], "Submit": "Hledat"
        })
        r.encoding = "utf-8"
        for el in BeautifulSoup(r.text, "html.parser").select("div.inzeraty.inzeratyflex"):
            a = el.select_one("h2.nadpisinzeraty a, h2.nadpis a")
            c = el.select_one("span.inzeratyprice, div.inzeratycena b")
            if not (a and c): continue

            odkaz = a["href"] if a["href"].startswith("http") else f"https://{sub}.bazos.cz{a['href']}"
            m_id = re.search(r"/inzerat/(\d+)/", odkaz)
            inz_id = m_id.group(1) if m_id else odkaz

            nazev = a.get_text(strip=True)
            popisek = p_el.get_text(" ", strip=True) if (p_el := el.select_one("div.popis")) else ""
            if any(b in f"{nazev} {popisek}".lower() for b in BLACKLIST): continue

            cena = c.get_text(strip=True)
            digits = re.sub(r"\D", "", cena)
            cena_num = 0 if "zdarma" in cena.lower() else (int(digits) if digits else -1)

            poloha = ""
            if lok := el.select_one("div.inzeratylokalitacena, div.inzeratylok"):
                for s in lok.select("span.inzeratyprice"): s.decompose()
                poloha = lok.get_text(" ", strip=True)

            praha = "praha" in poloha.lower() or bool(re.search(r"\b1\d{2}\s?\d{2}\b", poloha))
            if CONFIG["bez_prahy"] and praha: continue
            if CONFIG["zdarma"] and cena_num != 0: continue
            if not (CONFIG["cena_od"] <= cena_num <= CONFIG["cena_do"]): continue

            items.append({"id": inz_id, "nazev": nazev, "cena": cena, "poloha": poloha, "popisek": popisek, "odkaz": odkaz})
    except Exception as e:
        print(f"Chyba {sub}:", e)
    return items

def posli_email(nove):
    user = os.environ["EMAIL_USER"]
    pwd = os.environ["EMAIL_PASS"]
    host = os.environ.get("SMTP_HOST", "https://gmail.com").replace("https://", "").strip("/")

    msg = EmailMessage()
    msg["Subject"] = f"Bazoš ({len(nove)} nových): {nove[0]['nazev']} ({nove[0]['cena']})"
    msg["From"] = user
    msg["To"] = user

    radky = [f"• {i['nazev']} — {i['cena']} ({i['poloha']})\n  {i['odkaz']}\n  {i['popisek'][:140]}\n" for i in nove]
    msg.set_content("\n".join(radky))

    with smtplib.SMTP_SSL(host, 465) as s:
        s.login(user, pwd)
        s.send_message(msg)
    print(f"Odeslán e-mail s {len(nove)} inzeráty.")

if __name__ == "__main__":
    prvni_beh = not os.path.exists(SEEN_FILE)
    seen = set(json.load(open(SEEN_FILE, encoding="utf-8"))) if not prvni_beh else set()

    subs = RUBRIKY if CONFIG["rubrika"] == "vse" else [CONFIG["rubrika"]]
    with ThreadPoolExecutor(6) as ex:
        raw = [it for res in ex.map(fetch_sub, subs) for it in res]

    nove = []
    for it in raw:
        if it["id"] not in seen:
            seen.add(it["id"])
            nove.append(it)

    json.dump(list(seen), open(SEEN_FILE, "w", encoding="utf-8"))
    if nove and not prvni_beh:
        posli_email(nove)
    else:
        print(f"Hotovo. Uloženo {len(seen)} ID, nových k odeslání: {0 if prvni_beh else len(nove)}")
