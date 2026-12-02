#!/usr/bin/env python3
"""Haalt een RSS- of Atom-feed op, filtert op zoekwoorden en schrijft:
  docs/feed.xml   gefilterde RSS 2.0-feed (te abonneren in elke feedreader)
  docs/feed.json  dezelfde items als JSON (voor de widget)
Alleen de Python-standaardbibliotheek. Draait elk uur via GitHub Actions.
"""
import email.utils
import html
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
SOURCE = os.environ.get("FEED_URL", "https://www.distrifood.nl/rss.xml")
KEYWORDS_FILE = ROOT / "keywords.txt"
OUT_DIR = ROOT / "docs"
MAX_ITEMS = 100


def load_keywords():
    words, exclude = [], []
    for line in KEYWORDS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-"):
            exclude.append(line[1:].strip().lower())
        else:
            words.append(line.lower())
    return words, exclude


def local(tag):
    return tag.rsplit("}", 1)[-1]


def child(el, name):
    return next((c for c in el if local(c.tag) == name), None)


def text(el, name):
    c = child(el, name)
    return (c.text or "").strip() if c is not None else ""


def item_link(el):
    links = [c for c in el if local(c.tag) == "link"]
    for c in links:  # Atom: voorkeur voor rel="alternate"
        if c.get("href") and c.get("rel", "alternate") == "alternate":
            return c.get("href")
    for c in links:
        if c.get("href"):
            return c.get("href")
        if c.text and c.text.strip():
            return c.text.strip()
    return ""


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


def strip_html(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "vmt-rss-filter/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def main():
    keywords, excludes = load_keywords()
    root = ET.fromstring(fetch(SOURCE))

    entries = []
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = text(el, "title")
        summary = strip_html(
            text(el, "description") or text(el, "summary") or text(el, "content")
        )
        date = parse_date(text(el, "pubDate") or text(el, "published") or text(el, "updated"))
        haystack = f"{title} {summary}".lower()

        if excludes and any(x in title.lower() for x in excludes):
            continue
        matched = [k for k in keywords if k in haystack]
        if keywords and not matched:
            continue
        entries.append({
            "title": title,
            "link": item_link(el),
            "date": date.isoformat() if date else None,
            "summary": summary[:400],
            "matched": matched,
            "_ts": date.timestamp() if date else 0,
        })

    entries.sort(key=lambda e: e["_ts"], reverse=True)
    entries = entries[:MAX_ITEMS]
    for e in entries:
        e.pop("_ts")

    now = datetime.now(timezone.utc)
    OUT_DIR.mkdir(exist_ok=True)

    (OUT_DIR / "feed.json").write_text(
        json.dumps({
            "generated": now.isoformat(),
            "source": SOURCE,
            "count": len(entries),
            "items": entries,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")
    ET.SubElement(ch, "title").text = "VMT gefilterd (distrifood)"
    ET.SubElement(ch, "link").text = "https://redactievmt.github.io/vmt-rss-filter/"
    ET.SubElement(ch, "description").text = "Gefilterde items op VMT-onderwerpen"
    ET.SubElement(ch, "lastBuildDate").text = email.utils.format_datetime(now)
    for e in entries:
        it = ET.SubElement(ch, "item")
        ET.SubElement(it, "title").text = e["title"]
        ET.SubElement(it, "link").text = e["link"]
        ET.SubElement(it, "guid").text = e["link"]
        ET.SubElement(it, "description").text = e["summary"]
        if e["date"]:
            ET.SubElement(it, "pubDate").text = email.utils.format_datetime(
                datetime.fromisoformat(e["date"])
            )
    ET.ElementTree(rss).write(OUT_DIR / "feed.xml", encoding="utf-8", xml_declaration=True)

    print(f"{len(entries)} items geschreven naar docs/")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # zorgt dat de workflow zichtbaar faalt
        print(f"Fout: {exc}", file=sys.stderr)
        sys.exit(1)
