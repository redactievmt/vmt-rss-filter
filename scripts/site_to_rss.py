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
  title_suffix  optioneel: achtervoegsel dat van de titel wordt afgehaald
                (bijv. " - FNLI")
  date_position optioneel: "after" (standaard, datum staat onder de kop) of
                "before" (datum staat boven de kop)
  summary       optioneel: false laat de beschrijving weg (alleen kop en datum)

Datum: eerst de metatag van de artikelpagina; anders de datum (bijv.
"11 december 2026") die op het overzicht direct na de titel staat; anders
een datum in de tekst van de artikelpagina.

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


MONTHS = {}
for _i, _names in enumerate([
        ["januari", "jan"], ["februari", "feb"], ["maart", "mrt"], ["april", "apr"],
        ["mei"], ["juni", "jun"], ["juli", "jul"], ["augustus", "aug"],
        ["september", "sep", "sept"], ["oktober", "okt"], ["november", "nov"],
        ["december", "dec"]], start=1):
    for _name in _names:
        MONTHS[_name] = _i
DATE_RE = re.compile(r"(\d{1,2})\s+([a-zA-Z]+)\.?\s+(\d{4})")


NUM_DATE_RE = re.compile(r"(\d{1,2})-(\d{1,2})-(\d{4}|\d{2})\b")  # 02-12-2026 of 02-12-26
SLASH_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})\b")  # 16/12/2026


def _year(y):
    return int(y) + 2000 if len(y) == 2 else int(y)


def find_dates(text):
    """Alle datums in de vorm '11 december 2026', '02 dec. 2026' of '02-12-2026'
    uit een tekst, in volgorde van voorkomen."""
    found = []
    for m in DATE_RE.finditer(text or ""):
        month = MONTHS.get(m.group(2).lower())
        if month:
            found.append((m.start(), datetime(int(m.group(3)), month, int(m.group(1)),
                                              tzinfo=timezone.utc)))
    for m in SLASH_DATE_RE.finditer(text or ""):  # 16/12/2026
        try:
            found.append((m.start(), datetime(int(m.group(3)), int(m.group(2)),
                                              int(m.group(1)), tzinfo=timezone.utc)))
        except ValueError:
            continue
    for m in NUM_DATE_RE.finditer(text or ""):
        try:
            found.append((m.start(), datetime(_year(m.group(3)), int(m.group(2)),
                                              int(m.group(1)), tzinfo=timezone.utc)))
        except ValueError:
            continue
    return [dt for _, dt in sorted(found, key=lambda x: x[0])]


def find_date(text):
    dates = find_dates(text)
    return dates[0] if dates else None


def date_near(before, after, position):
    """Datum bij een link. position='before': de datum staat boven de kop;
    position='after': de datum staat na de kop (standaard)."""
    if position == "before":
        dates = find_dates(before)
        return dates[-1] if dates else None
    return find_date(after)


class Links(HTMLParser):
    """Verzamelt links met hun label, en de tekst die direct na de link staat
    (daar staat op veel overzichtspagina's de datum)."""

    def __init__(self):
        super().__init__()
        self.links = []          # [href, label, tekst_voor_link, tekst_na_link]
        self._href = None
        self._text = []
        self._gap = []           # tekst buiten links, sinds de vorige link
        self._before = ""
        self._after = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []
            self._before = "".join(self._gap)[-300:]
            self._gap = []
            self._after = None

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)
            return
        self._gap.append(data)
        if self._after is not None and len(self._after) < 300:
            self._after.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            label = re.sub(r"\s+", " ", " ".join(self._text)).strip()
            self._after = []
            self.links.append([self._href, label, self._before, self._after])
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


def article(url, label, listing_date, title_suffix):
    raw = get(url).decode("utf-8", "replace")
    parser = Meta()
    parser.feed(raw)
    m = parser.meta
    strip = lambda t: t[: -len(title_suffix)] if title_suffix and t.endswith(title_suffix) else t
    title = strip(clean(m.get("og:title")) or clean(parser.title) or label)
    summary = clean(m.get("og:description") or m.get("description") or "")
    date = (parse_date(m.get("article:published_time") or m.get("time") or m.get("date"))
            or listing_date or find_date(clean(raw)))
    return title, summary, date


def main(cfg_path):
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    listing = cfg["listing_url"]
    pattern = re.compile(cfg["link_pattern"])
    keywords = [k.lower() for k in cfg.get("keywords", [])]
    excludes = [x.lower() for x in cfg.get("exclude", [])]
    max_items = cfg.get("max_items", 30)
    title_suffix = cfg.get("title_suffix", "")
    date_position = cfg.get("date_position", "after")
    with_summary = cfg.get("summary", True)

    links = Links()
    links.feed(get(listing).decode("utf-8", "replace"))

    # Eén artikel kan meerdere links hebben (kop en "Lees meer"); neem de
    # eerste gevonden datum en het langste label.
    found = {}
    for href, label, before, after in links.links:
        url = urljoin(listing, href).split("#")[0]
        if not pattern.search(urlparse(url).path):
            continue
        date = date_near(before, f"{label} {' '.join(after)}", date_position)
        prev_label, prev_date = found.get(url, ("", None))
        found[url] = (max(label, prev_label, key=len), prev_date or date)
    candidates = [(url, label, date) for url, (label, date) in found.items()][:max_items]

    entries = []
    for url, label, listing_date in candidates:
        if not allowed(url):
            print(f"Overgeslagen (robots.txt): {url}")
            continue
        try:
            title, summary, date = article(url, label, listing_date, title_suffix)
        except Exception as exc:
            print(f"Pagina niet gelezen ({exc}): {url}")
            title, summary, date = label, "", listing_date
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
            "summary": summary[:400] if with_summary else "",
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
