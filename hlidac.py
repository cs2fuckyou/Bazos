import json
import os
import re
import smtplib
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

RUBRIKY = (
    "knihy", "elektro", "pc", "mobil", "nabytek", "dum", "deti",
    "obleceni", "sport", "auto", "hudba", "foto", "ostatni",
)
BLACKLIST = ("koupím", "koupim", "sháním", "shanim", "poptávám", "poptavam", "odvezu", "vykoupím", "vykup")
CONFIG_FILE = Path("config.json")
SEEN_FILE = Path("seen.json")
FEED_FILE = Path("docs/feed.json")
CONFIG_KEYS = {"rubrika", "hledat", "cena_od", "cena_do", "zdarma", "bez_prahy", "psc"}


def load_config():
    with CONFIG_FILE.open(encoding="utf-8") as file:
        config = json.load(file)
    missing = CONFIG_KEYS - config.keys()
    if missing:
        raise ValueError(f"V config.json chybí pole: {', '.join(sorted(missing))}")
    if config["rubrika"] != "vse" and config["rubrika"] not in RUBRIKY:
        raise ValueError(f"Neznámá rubrika: {config['rubrika']}")
    config["cena_od"] = int(config["cena_od"])
    config["cena_do"] = int(config["cena_do"])
    config["psc"] = re.sub(r"\D", "", str(config["psc"]))
    if config["cena_od"] < 0 or config["cena_do"] < config["cena_od"]:
        raise ValueError("Rozmezí cen v config.json není platné.")
    return config


def fetch_sub(sub, config):
    items = []
    try:
        response = requests.get(
            f"https://{sub}.bazos.cz/",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
            params={
                "hledat": config["hledat"],
                "rubriky": sub,
                "cenaod": config["cena_od"],
                "cenado": config["cena_do"],
                "Submit": "Hledat",
            },
        )
        response.raise_for_status()
        response.encoding = "utf-8"
        for element in BeautifulSoup(response.text, "html.parser").select("div.inzeraty.inzeratyflex"):
            anchor = element.select_one("h2.nadpisinzeraty a, h2.nadpis a")
            price_element = element.select_one("span.inzeratyprice, div.inzeratycena b")
            if not (anchor and price_element):
                continue

            link = urljoin(f"https://{sub}.bazos.cz/", anchor.get("href", ""))
            match = re.search(r"/inzerat/(\d+)/", link)
            item_id = match.group(1) if match else link
            title = anchor.get_text(strip=True)
            description_element = element.select_one("div.popis")
            description = description_element.get_text(" ", strip=True) if description_element else ""
            if any(word in f"{title} {description}".lower() for word in BLACKLIST):
                continue

            price = price_element.get_text(strip=True)
            digits = re.sub(r"\D", "", price)
            numeric_price = 0 if "zdarma" in price.lower() else (int(digits) if digits else -1)

            location = ""
            if location_element := element.select_one("div.inzeratylokalitacena, div.inzeratylok"):
                for span in location_element.select("span.inzeratyprice"):
                    span.decompose()
                location = location_element.get_text(" ", strip=True)

            is_prague = "praha" in location.lower() or bool(re.search(r"\b1\d{2}\s?\d{2}\b", location))
            if config["bez_prahy"] and is_prague:
                continue
            if config["zdarma"] and numeric_price != 0:
                continue
            if not config["cena_od"] <= numeric_price <= config["cena_do"]:
                continue
            if config["psc"] and config["psc"] not in re.sub(r"\D", "", location):
                continue

            image_element = element.select_one("img")
            image = ""
            if image_element:
                image = image_element.get("data-src") or image_element.get("data-original") or image_element.get("src") or ""
                if image.startswith("data:"):
                    image = image_element.get("data-src") or image_element.get("data-original") or ""
                if image:
                    image = urljoin(f"https://{sub}.bazos.cz/", image)

            date_element = element.select_one(
                ".inzeratydatum, .inzeratydate, .inzeratyview, time"
            )
            date = date_element.get_text(" ", strip=True) if date_element else ""
            items.append(
                {
                    "id": item_id,
                    "nazev": title,
                    "cena": price,
                    "poloha": location,
                    "datum": date,
                    "popis": description,
                    "odkaz": link,
                    "obrazek": image,
                }
            )
    except requests.RequestException as error:
        print(f"Chyba při načítání {sub}: {error}")
    return items


def save_feed(new_items):
    FEED_FILE.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if FEED_FILE.exists():
        with FEED_FILE.open(encoding="utf-8") as file:
            existing = json.load(file)

    combined = new_items + existing
    unique = []
    seen_ids = set()
    for item in combined:
        if item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            unique.append(item)
    with FEED_FILE.open("w", encoding="utf-8") as file:
        json.dump(unique[:100], file, ensure_ascii=False, indent=2)
        file.write("\n")


def posli_email(nove):
    user = os.environ["EMAIL_USER"]
    password = os.environ["EMAIL_PASS"]
    host = os.environ.get("SMTP_HOST", "smtp.seznam.cz").replace("https://", "").strip("/")

    message = EmailMessage()
    message["Subject"] = f"Bazoš ({len(nove)} nových): {nove[0]['nazev']} ({nove[0]['cena']})"
    message["From"] = user
    message["To"] = user

    rows = [
        f"• {item['nazev']} — {item['cena']} ({item['poloha']})\n"
        f"  {item['odkaz']}\n  {item['popis'][:140]}\n"
        for item in nove
    ]
    message.set_content("\n".join(rows))

    with smtplib.SMTP_SSL(host, 465) as smtp:
        smtp.login(user, password)
        smtp.send_message(message)
    print(f"Odeslán e-mail s {len(nove)} inzeráty.")


if __name__ == "__main__":
    config = load_config()
    first_run = not SEEN_FILE.exists()
    if first_run:
        seen = set()
    else:
        with SEEN_FILE.open(encoding="utf-8") as file:
            seen = set(json.load(file))

    subs = RUBRIKY if config["rubrika"] == "vse" else [config["rubrika"]]
    with ThreadPoolExecutor(6) as executor:
        raw = [
            item
            for result in executor.map(fetch_sub, subs, [config] * len(subs))
            for item in result
        ]

    new_items = []
    for item in raw:
        if item["id"] not in seen:
            seen.add(item["id"])
            new_items.append(item)

    with SEEN_FILE.open("w", encoding="utf-8") as file:
        json.dump(list(seen), file)
        file.write("\n")
    save_feed(new_items)

    if new_items and not first_run:
        posli_email(new_items)
    else:
        print(f"Hotovo. Uloženo {len(seen)} ID, nových k odeslání: {0 if first_run else len(new_items)}")
