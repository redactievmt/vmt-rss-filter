#!/usr/bin/env python3
"""Maakt een RSS-feed van een website die zelf geen feed aanbiedt.

Gebruik:  python scripts/site_to_rss.py sites/<naam>.json

Config (JSON):
  name          mapnaam onder docs/ (bijv. "bakkerswereld")
  listing_url   pagina met het overzicht van artikelen
  link_pattern  regex op het pad van een link; alleen links die hierop passen
                zijn artikelen (bijv. "/artikel/\\d+" of "/\\d{6}/")
  max_items     maximaal aantal artikelen (standaard 30)
  title         optioneel: titel van de feed
  keywords      optioneel: alleen artikelen met één van deze woorden in titel
                of beschrijving
  exclude       optioneel: artikelen met één van deze woorden in de titel vallen af

Per artikel wordt de pagina geopend om titel, beschrijving en datum te lezen
(Open Graph-tags, <title> en <time>). Respecteert robots.txt en wacht een
seconde tussen de verzoeken. Gebruikt alleen de Python-standaardbibliotheek.
"""
import email.utils
import html
import json
import re
import sys
import time
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
UA = "vmt-site-to-rss/1.0 (+https://github.com/redactievmt/vmt-rss-filter)"
_robots = {}


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            label = re.sub(r"\s+", " ", " ".join(self._text)).strip()
            self.links.append((self._href, label))
            self._href = None


class Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta = {}
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = a.get("property") or a.get("name")
            if key and a.get("content") is not None:
                self.meta.setdefault(key.lower(), a["content"])
        elif tag == "time" and a.get("datetime"):
            self.meta.setdefault("time", a["datetime"])
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def get(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def allowed(url):
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(get(base + "/robots.txt").decode("utf-8", "replace").splitlines())
        except Exception:
            rp.parse([])  # geen (bereikbare) robots.txt: geen beperkingen
        _robots[base] = rp
    return _robots[base].can_fetch(UA, url)


def parse_date(value):
    if not value:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def clean(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def article(url, label):
    parser = Meta()
    parser.feed(get(url).decode("utf-8", "replace"))
    m = parser.meta
    title = clean(m.get("og:title")) or clean(parser.title) or label
    summary = clean(m.get("og:description") or m.get("description") or "")
    date = parse_date(m.get("article:published_time") or m.get("time") or m.get("date"))
    return title, summary, date


def main(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    listing = cfg["listing_url"]
    pattern = re.compile(cfg["link_pattern"])
    keywords = [k.lower() for k in cfg.get("keywords", [])]
    excludes = [x.lower() for x in cfg.get("exclude", [])]
    max_items = cfg.get("max_items", 30)

    links = Links()
    links.feed(get(listing).decode("utf-8", "replace"))

    candidates, seen = [], set()
    for href, label in links.links:
        url = urljoin(listing, href).split("#")[0]
        if url in seen or not pattern.search(urlparse(url).path):
            continue
        seen.add(url)
        candidates.append((url, label))
    candidates = candidates[:max_items]

    entries = []
    for url, label in candidates:
        if not allowed(url):
            print(f"Overgeslagen (robots.txt): {url}")
            continue
        try:
            title, summary, date = article(url, label)
        except Exception as exc:
            print(f"Pagina niet gelezen ({exc}): {url}")
            title, summary, date = label, "", None
        time.sleep(1)

        if any(x in title.lower() for x in excludes):
            continue
        haystack = f"{title} {summary}".lower()
        matched = [k for k in keywords if k in haystack]
        if keywords and not matched:
            continue
        entries.append({
            "title": title or "(zonder titel)",
            "link": url,
            "date": date,
            "summary": summary[:400],
            "matched": matched,
        })

    entries.sort(key=lambda e: e["date"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    out_dir = ROOT / "docs" / cfg["name"]
    out_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    feed_title = cfg.get("title", cfg["name"])

    (out_dir / "feed.json").write_text(json.dumps({
        "generated": now.isoformat(),
        "source": listing,
        "count": len(entries),
        "items": [{**e, "date": e["date"].isoformat() if e["date"] else None} for e in entries],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = feed_title
    ET.SubElement(ch, "link").text = listing
    ET.SubElement(ch, "description").text = f"Gegenereerd uit {listing}"
    ET.SubElement(ch, "lastBuildDate").text = email.utils.format_datetime(now)
    for e in entries:
        it = ET.SubElement(ch, "item")
        ET.SubElement(it, "title").text = e["title"]
        ET.SubElement(it, "link").text = e["link"]
        ET.SubElement(it, "guid").text = e["link"]
        ET.SubElement(it, "description").text = e["summary"]
        if e["date"]:
            ET.SubElement(it, "pubDate").text = email.utils.format_datetime(e["date"])
    ET.ElementTree(rss).write(out_dir / "feed.xml", encoding="utf-8", xml_declaration=True)

    print(f"{cfg['name']}: {len(entries)} items geschreven naar docs/{cfg['name']}/")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Gebruik: python scripts/site_to_rss.py sites/<naam>.json")
    try:
        main(sys.argv[1])
    except Exception as exc:
        print(f"Fout: {exc}", file=sys.stderr)
        sys.exit(1)
