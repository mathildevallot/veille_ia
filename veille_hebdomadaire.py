#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Veille hebdo sur la Géomatique, IA & Data

- extraction automatique du contenu des articles (trafilatura) ;
- résumés extractifs de 5 lignes dans la langue d'origine (local, gratuit, sans IA) ;
- indicateurs d'importance et statistiques ;
- résumés mémorisés dans SQLite ;
- newsletter HTML compatible avec les messageries.

Dépendances : pip install -r requirements.txt
Usage : python weekly_digest.py [--dry-run] [--ignore-history] [--refresh-summaries] [--debug]
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import json
import logging
import math
import os
import re
import smtplib
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import feedparser
import requests
from dotenv import load_dotenv

try:
    import trafilatura
except ImportError:  # le script reste utilisable : repli sur le texte du flux RSS
    trafilatura = None

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "veille_history.db")))
DAYS_BACK = int(os.getenv("DAYS_BACK", "30"))
MAIL_TO = os.getenv("MAIL_TO", "")
TIMEOUT = int(os.getenv("HTTP_TIMEOUT", "25"))
WORKERS = int(os.getenv("EXTRACT_WORKERS", "4"))
SUMMARY_LINES = 5
LINE_MAX_CHARS = int(os.getenv("LINE_MAX_CHARS", "190"))
MAX_PAGE_BYTES = 3_000_000
SUMMARY_VERSION = 1  # à incrémenter si l'algorithme de résumé change

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

DEFAULT_SECTION = "Géomatique, SIG et retours d'expérience"

SECTIONS = {
    "IA, GeoAI et usages appliqués": {
        "quota": int(os.getenv("PER_IA", "4")), "color": "#6d4aff",
        "terms": ["geoai", "ia", "ai", "intelligence artificielle", "artificial intelligence",
                  "machine learning", "deep learning", "llm", "vision"]
    },
    DEFAULT_SECTION: {
        "quota": int(os.getenv("PER_GEOMATIQUE", "5")), "color": "#0f8a6c",
        "terms": ["geospatial", "géospatial", "geomatics", "géomatique", "gis", "sig", "qgis",
                  "télédétection", "remote sensing", "lidar", "cartographie", "mapping", "geotribu"]
    },
    "Data, numérique et géodonnées": {
        "quota": int(os.getenv("PER_DATA", "4")), "color": "#1769d2",
        "terms": ["database", "base de données", "postgis", "postgresql", "data", "données",
                  "géodonnées", "gouvernance", "open data"]
    },
    "Outils logiciels et nouveautés SIG": {
        "quota": int(os.getenv("PER_LOGICIELS", "5")), "color": "#c2620a",
        "terms": ["qgis", "arcgis", "esri", "gdal", "proj", "geoserver", "plugin", "release",
                  "version", "nouveauté", "ign", "cerema"]
    },
    "Projets, territoires et innovations": {
        "quota": int(os.getenv("PER_PROJETS", "4")), "color": "#b8336a",
        "terms": ["jumeau numérique", "digital twin", "smart city", "urbanisme", "mobilité",
                  "biodiversité", "climat", "territoire"]
    },
}

# Poids des sources dans le score d'importance (sur 15) : à ajuster selon vos priorités
SOURCE_WEIGHTS = {
    "Geotribu": 15, "IGN": 15, "Cerema": 13, "QGIS Blog": 13, "SIGMAG": 12,
    "DécryptaGéo": 12, "Esri France": 10, "Esri Blog": 9, "Lutra Consulting": 10,
    "Planet QGIS": 10, "GéoRezo": 8,
}

RSS_SOURCES = {
    "Geotribu": ["https://geotribu.fr/feed_rss.xml", "https://geotribu.fr/rdp/rss.xml"],
    "SIGMAG": ["https://www.sigmag.fr/rss.xml", "https://www.sigmag.fr/feed/"],
    "DécryptaGéo": ["https://decryptageoforum.fr/feed/", "https://www.georezo.net/forum/rss.php"],
    "IGN": ["https://www.ign.fr/articles/feed", "https://www.ign.fr/rss.xml"],
    "QGIS Blog": ["https://blog.qgis.org/feed/"],
    "Planet QGIS": ["https://planet.qgis.org/feeds/all.atom.xml"],
    "Lutra Consulting": ["https://www.lutraconsulting.co.uk/blogs/rss.xml"],
    "Esri France": ["https://www.esrifrance.fr/rss.xml"],
    "Esri Blog": ["https://www.esri.com/arcgis-blog/feed/?post_type=blog"],
    "Cerema": ["https://www.cerema.fr/fr/actualites/rss.xml"],
    "GéoRezo": ["https://georezo.net/forum/index.php?type=rss;action=.xml"]
}

GITHUB_REPOS = ["qgis/QGIS", "OSGeo/gdal", "OSGeo/PROJ"]

EVENT_FEEDS = ["GéoRezo", "Esri France", "QGIS Blog", "Lutra Consulting", "DécryptaGéo", "Geotribu"]
EVENT_RE = re.compile(r"conference|conférence|summit|webinar|webinaire|salon|journée|workshop|"
                      r"meetup|hackfest|geodatadays|geo data days|colloque|forum|rencontres", re.I)
EVENT_LINKS = [
    ("GeoDataDays", "https://www.geodatadays.fr/"),
    ("Esri France – événements", "https://www.esrifrance.fr/"),
    ("QGIS – événements", "https://qgis.org/"),
    ("GéoRezo – agenda", "https://georezo.net/"),
    ("Geotribu", "https://geotribu.fr/"),
]

STOPWORDS = {
    "fr": set("""a afin ai ainsi alors au aussi autre aux avec avoir c car ce cela ces cette ceux
        chaque comme d dans de depuis des deux donc dont du elle elles en encore entre est et etaient
        etait ete etre eu fait faire il ils j je l la le les leur leurs lors lui m mais me meme mes
        mon n ne nos notre nous on ont ou par pas peu peut plus pour qu quand que quel quelle qui s sa
        sans se sera ses si son sont sous sur t ta te tes toujours tous tout toute toutes tres un une
        vers vos votre vous y""".split()),
    "en": set("""a about after all also an and any are as at be been but by can could did do does for
        from had has have he her his how i if in into is it its just may more most new no not now of
        on one only or other our out over s she so some such than that the their them then there these
        they this those to up us was we were what when which who will with would you your""".split()),
}

BOILERPLATE_RE = re.compile(
    r"cookie|newsletter|abonnez|s'abonner|subscribe|sign up|suivez[- ]nous|follow us|"
    r"tous droits réservés|all rights reserved|politique de confidentialité|privacy policy|"
    r"lire la suite|read more|the post .+ appeared first|est apparu en premier|"
    r"partager sur|share on|javascript", re.I)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("veille")


# ---------------------------------------------------------------- Utilitaires
def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def clean(value):
    value = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def norm(value):
    value = unicodedata.normalize("NFKD", clean(value).lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def has_term(normalized_text, term):
    """Mot entier (pluriel toléré) : « ia » ne doit pas matcher « via »."""
    return re.search(rf"\b{re.escape(norm(term))}s?\b", normalized_text) is not None


def normalize_url(url):
    try:
        p = urlsplit((url or "").strip())
        if p.scheme not in ("http", "https") or not p.netloc:
            return ""
        path = p.path.rstrip("/") or "/"
        # on conserve les paramètres utiles (?p=123), on retire le pistage
        query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                           if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")])
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), path, query, ""))
    except Exception:
        return ""


def to_naive_utc(value):
    if value.tzinfo:
        value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return value


def parse_date(value):
    if not value:
        return None
    try:
        if isinstance(value, time.struct_time):
            return dt.datetime(*value[:6])
        return to_naive_utc(email.utils.parsedate_to_datetime(str(value)))
    except Exception:
        try:
            return to_naive_utc(dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")))
        except Exception:
            return None


def detect_language(text):
    words = norm(text).split()[:600]
    fr = sum(w in {"le", "la", "les", "des", "une", "pour", "avec", "et", "de", "en", "est", "dans"} for w in words)
    en = sum(w in {"the", "and", "for", "with", "from", "is", "of", "to", "are", "this"} for w in words)
    return "fr" if fr >= en else "en"


def strip_markdown(text):
    text = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*#{1,6}\s*", "", text)
    return re.sub(r"[*`>|]+", " ", text)


# ---------------------------------------------------------------- Base SQLite
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS articles (
        id INTEGER PRIMARY KEY, url_norm TEXT UNIQUE, title_norm TEXT, title TEXT, url TEXT,
        pub_date TEXT, source TEXT, section TEXT, score REAL, justification TEXT,
        language TEXT, sent_at TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, dry_run INTEGER,
        stats_json TEXT, status TEXT)""")
    # Nouvelle table : l'historique existant n'est pas modifié
    con.execute("""CREATE TABLE IF NOT EXISTS summaries (
        url_norm TEXT PRIMARY KEY, title TEXT, language TEXT, summary_json TEXT,
        word_count INTEGER, origin TEXT, version INTEGER, created_at TEXT)""")
    con.commit()
    return con


def load_summary(con, url):
    """Seuls les résumés tirés de la page sont réutilisés ; les replis sont retentés."""
    row = con.execute("SELECT * FROM summaries WHERE url_norm=? AND version=? AND origin='page'",
                      (url, SUMMARY_VERSION)).fetchone()
    if not row:
        return None
    return {"summary": json.loads(row["summary_json"]), "language": row["language"],
            "word_count": row["word_count"], "origin": row["origin"]}


def save_summary(con, item):
    con.execute("""INSERT OR REPLACE INTO summaries
                (url_norm,title,language,summary_json,word_count,origin,version,created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (item["url"], item["title"], item["language"],
                 json.dumps(item["summary"], ensure_ascii=False), item["word_count"],
                 item["origin"], SUMMARY_VERSION, utcnow().isoformat()))


def already_sent(con, item):
    row = con.execute("SELECT 1 FROM articles WHERE sent_at IS NOT NULL AND (url_norm=? OR title_norm=?)",
                      (normalize_url(item["url"]), norm(item["title"]))).fetchone()
    return bool(row)


def mark_sent(con, items, sent_at):
    for item in items:
        con.execute("""INSERT INTO articles(url_norm,title_norm,title,url,pub_date,source,section,
                    score,justification,language,sent_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(url_norm) DO UPDATE SET sent_at=excluded.sent_at,
                    score=excluded.score, section=excluded.section,
                    justification=excluded.justification""",
                    (normalize_url(item["url"]), norm(item["title"]), item["title"], item["url"],
                     item["date"].isoformat(), item["source"], item["section"], item["score"],
                     item["justification"], item["language"], sent_at))
    con.commit()


# ---------------------------------------------------------------- Collecte
def fetch_feed(url, since, source):
    try:
        response = SESSION.get(url, timeout=TIMEOUT)
        response.raise_for_status()
        parsed = feedparser.parse(response.content)

        if parsed.bozo and not parsed.entries:
            log.warning("Flux invalide ou vide pour %s (%s) : %s", source, url, parsed.bozo_exception)
            return []

        items = []
        for e in parsed.entries:
            date = parse_date(e.get("published_parsed") or e.get("updated_parsed")
                              or e.get("published") or e.get("updated"))
            date_known = date is not None
            date = date or utcnow()
            link = normalize_url(e.get("link", ""))
            title = clean(e.get("title", ""))
            if date < since or not link or not title:
                continue
            body = e.get("content") or []
            items.append({"title": title, "url": link,
                          "abstract": clean(e.get("summary", "") or e.get("description", "")),
                          "feed_content": clean(body[0].get("value", "")) if body else "",
                          "date": date, "date_known": date_known, "source": source, "language": None})

        log.info("-> Source [%s] : %d articles valides trouvés via %s", source, len(items), url)
        return items
    except Exception as exc:
        log.warning("-> Source [%s] inaccessible (%s) : %s", source, url, exc)
        return []


def github_releases(since):
    found = []
    for repo in GITHUB_REPOS:
        try:
            r = SESSION.get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 5}, timeout=TIMEOUT)
            r.raise_for_status()
            for rel in r.json():
                published = parse_date(rel.get("published_at"))
                date = published or utcnow()
                url = normalize_url(rel.get("html_url", ""))
                title = clean(f"{repo} {rel.get('tag_name', '')} — {rel.get('name') or ''}")
                if date >= since and url:
                    # les notes de version viennent de l'API : inutile d'extraire la page
                    notes = strip_markdown(rel.get("body") or "")[:20000]
                    found.append({"title": title, "url": url, "abstract": clean(notes)[:5000],
                                  "api_content": notes, "date": date, "date_known": bool(published),
                                  "source": f"GitHub · {repo}", "language": "en"})
        except Exception as exc:
            log.warning("GitHub %s indisponible : %s", repo, exc)
    return found


def collect_sources(since):
    all_items = []
    for source, urls in RSS_SOURCES.items():
        for url in urls:
            res = fetch_feed(url, since, source)
            if res:
                all_items.extend(res)
                break
        else:
            log.info("-> Source [%s] : aucun article récupéré.", source)

    all_items.extend(github_releases(since))
    log.info("=== Total candidats bruts collectés : %d ===", len(all_items))
    return all_items


# ---------------------------------------------------------------- Extraction
def extract_page(url):
    if trafilatura is None:
        return ""
    try:
        with SESSION.get(url, timeout=TIMEOUT, stream=True) as r:
            r.raise_for_status()
            if "html" not in r.headers.get("Content-Type", "").lower():
                return ""
            data = bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data) > MAX_PAGE_BYTES:
                    break
        return trafilatura.extract(bytes(data), include_comments=False, include_tables=False) or ""
    except Exception as exc:
        log.debug("Extraction impossible pour %s : %s", url, exc)
        return ""


# ---------------------------------------------------------------- Résumé extractif
def split_sentences(text):
    sentences = []
    for block in (text or "").split("\n"):
        block = re.sub(r"\s+", " ", block).strip(" -•–\t")
        # coupe après . ! ? … suivis d'une majuscule, d'un chiffre ou d'un guillemet
        for s in re.split(r"(?<=[.!?…])\s+(?=[A-ZÀ-ÖØ-Þ0-9«\"“])", block):
            s = s.strip()
            if 40 <= len(s) <= 500 and len(s.split()) >= 6 and not BOILERPLATE_RE.search(s):
                sentences.append(s)
    return sentences


def shorten(sentence, limit=LINE_MAX_CHARS):
    if len(sentence) <= limit:
        return sentence
    return sentence[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def summarize(text, title, language, n=SUMMARY_LINES):
    """Sélectionne jusqu'à n phrases de l'article (fréquence des mots, titre, position).
    Aucune phrase n'est réécrite : la langue d'origine est donc conservée."""
    sentences = split_sentences(text)[:200]
    if not sentences:
        return []
    stop = STOPWORDS.get(language, STOPWORDS["fr"])
    tokens = [{w for w in norm(s).split() if w not in stop and len(w) > 2} for s in sentences]
    freq = Counter(w for words in tokens for w in words)
    title_words = {w for w in norm(title).split() if w not in stop and len(w) > 2}

    scores = []
    for i, words in enumerate(tokens):
        if not words:
            scores.append(0.0)
            continue
        base = sum(freq[w] for w in words) / (len(words) ** 0.7)
        title_bonus = 1 + 0.4 * len(words & title_words) / max(len(title_words), 1)
        position_bonus = 1.35 if i == 0 else 1.15 if i < 4 else 1.0
        scores.append(base * title_bonus * position_bonus)

    ranked = sorted(range(len(sentences)), key=lambda i: scores[i], reverse=True)
    chosen = []
    for i in ranked:
        # écarte les phrases quasi identiques
        if all(len(tokens[i] & tokens[j]) / max(len(tokens[i] | tokens[j]), 1) < 0.6 for j in chosen):
            chosen.append(i)
        if len(chosen) == n:
            break
    return [shorten(sentences[i]) for i in sorted(chosen)]


def enrich(item):
    """Extraction + résumé d'un article (exécuté en parallèle, sans accès SQLite)."""
    if item.get("api_content"):
        text, origin = item["api_content"], "page"
    else:
        text, origin = extract_page(item["url"]), "page"
        if len(text.split()) < 60:  # page vide, protégée ou rendue en JavaScript
            text = max(item.get("feed_content", ""), item.get("abstract", ""), key=len)
            origin = "flux"
    language = detect_language(item["title"] + " " + text) if text else item["language"]
    summary = summarize(text, item["title"], language)
    item.update(summary=summary, language=language, word_count=len(text.split()),
                origin=origin if summary else "aucun")
    return item


def add_summaries(con, items, refresh, stats):
    todo = []
    for item in items:
        cached = None if refresh else load_summary(con, item["url"])
        if cached:
            item.update(cached)
            stats["resumes_en_cache"] += 1
        else:
            todo.append(item)
    with ThreadPoolExecutor(max_workers=max(WORKERS, 1)) as pool:
        for item in pool.map(enrich, todo):
            save_summary(con, item)
            stats["resumes_generes"] += 1
    con.commit()
    for item in items:
        stats["origine_" + item["origin"]] += 1


# ---------------------------------------------------------------- Importance et sélection
def classify(item):
    title = norm(item["title"])
    body = norm(item["abstract"])
    best, best_score = DEFAULT_SECTION, 0
    for name, cfg in SECTIONS.items():
        score = sum(3 * has_term(title, t) + has_term(body, t) for t in cfg["terms"])
        if score > best_score:
            best, best_score = name, score
    return best


def score_item(item, now):
    """Score sur 100 : pertinence 45, fraîcheur 30, source 15, richesse 10."""
    title = norm(item["title"])
    body = norm(item["abstract"] + " " + " ".join(item.get("summary", [])))
    all_terms = {norm(t) for cfg in SECTIONS.values() for t in cfg["terms"]}
    in_title = {t for t in all_terms if has_term(title, t)}
    in_body = {t for t in all_terms - in_title if has_term(body, t)}
    relevance = min(45, 12 * len(in_title) + 5 * len(in_body))

    age = max((now - item["date"]).total_seconds() / 86400, 0)
    freshness = 30 * max(0, 1 - age / max(DAYS_BACK, 1)) if item["date_known"] else 10
    source = SOURCE_WEIGHTS.get(item["source"], 11)  # 11 : GitHub et autres
    words = item.get("word_count") or len(item["abstract"].split())
    richness = min(10, 10 * math.log1p(words) / math.log1p(800))

    item["score"] = round(relevance + freshness + source + richness, 1)
    reasons = []
    if in_title or in_body:
        reasons.append("mots-clés : " + ", ".join((sorted(in_title) + sorted(in_body))[:4]))
    reasons.append(f"publié il y a {int(age)} j" if item["date_known"] else "date inconnue")
    item["justification"] = " · ".join(reasons)


def importance(score):
    if score >= 70:
        return "Essentiel", "#b42318", "#fee4e2"
    if score >= 50:
        return "Important", "#93500a", "#fef0c7"
    return "À suivre", "#475467", "#eef0f3"


def assign_sections_equitably(items, now):
    """Remplit les quotas en alternant les sources, les meilleurs scores d'abord."""
    by_section = defaultdict(lambda: defaultdict(list))
    for item in items:
        item["section"] = classify(item)
        score_item(item, now)
        by_section[item["section"]][item["source"]].append(item)

    digest = {}
    for name, cfg in SECTIONS.items():
        queues = [sorted(q, key=lambda x: x["score"], reverse=True) for q in by_section[name].values()]
        selected = []
        while queues and len(selected) < cfg["quota"]:
            queues.sort(key=lambda q: q[0]["score"], reverse=True)
            for q in queues:
                if len(selected) < cfg["quota"]:
                    selected.append(q.pop(0))
            queues = [q for q in queues if q]
        digest[name] = selected
    return digest


def collect_events(items):
    events, seen = [], set()
    for item in items:
        if item["source"] not in EVENT_FEEDS or not EVENT_RE.search(item["title"]):
            continue
        key = norm(item["title"])
        if key in seen:
            continue
        seen.add(key)
        events.append(item)
    events.sort(key=lambda x: x["date"], reverse=True)
    return events[:int(os.getenv("PER_EVENTS", "5"))]


def build_takeaways(selected):
    """Les 3 meilleurs scores, de préférence dans des sections différentes."""
    ranked = sorted(selected, key=lambda x: x["score"], reverse=True)
    top, sections = [], set()
    for item in ranked:
        if item["section"] not in sections:
            top.append(item)
            sections.add(item["section"])
    top += [x for x in ranked if x not in top]
    return sorted(top[:3], key=lambda x: x["score"], reverse=True)


# ---------------------------------------------------------------- Rendu
def translation_url(url):
    return "https://translate.google.com/translate?sl=auto&tl=fr&u=" + quote(url, safe="")


def esc(value):
    return html.escape(str(value or ""), quote=True)


FONT = "font-family:Segoe UI,Helvetica,Arial,sans-serif;"


def badge(text, color, background):
    return (f'<span style="display:inline-block;padding:2px 9px;border-radius:10px;font-size:11px;'
            f'font-weight:bold;color:{color};background:{background};">{esc(text)}</span>')


def row(content, padding="0 28px"):
    return f'<tr><td style="padding:{padding};{FONT}">{content}</td></tr>'


def heading(text, color="#101828"):
    return row(f'<div style="font-size:18px;font-weight:bold;color:{color};border-bottom:3px solid {color};'
               f'padding-bottom:6px;">{esc(text)}</div>', "28px 28px 12px")


def kpi(value, label):
    return (f'<td width="25%" align="center" style="padding:14px 4px;background:#f4f6fb;border:4px solid #ffffff;{FONT}">'
            f'<div style="font-size:24px;font-weight:bold;color:#14344d;">{esc(value)}</div>'
            f'<div style="font-size:11px;color:#667085;">{esc(label)}</div></td>')


def bars(counter, colors=None):
    """Histogramme en tableaux HTML : s'affiche sans images ni JavaScript."""
    top = max(counter.values(), default=1)
    out = ['<table role="presentation" width="100%" cellpadding="0" cellspacing="0">']
    for label, count in counter.most_common(8):
        color = (colors or {}).get(label, "#2a7f9e")
        width = max(4, round(100 * count / top))
        out.append(
            f'<tr><td width="44%" style="font-size:12px;color:#475467;padding:3px 8px 3px 0;{FONT}">{esc(label)}</td>'
            f'<td width="48%"><table role="presentation" width="{width}%" cellpadding="0" cellspacing="0"><tr>'
            f'<td height="9" bgcolor="{color}" style="font-size:1px;line-height:9px;">&nbsp;</td></tr></table></td>'
            f'<td width="8%" align="right" style="font-size:12px;font-weight:bold;{FONT}">{count}</td></tr>')
    out.append("</table>")
    return "".join(out)


def card(item, color):
    label, fg, bg = importance(item["score"])
    date = f"{item['date']:%d/%m/%Y}" if item["date_known"] else "date inconnue"
    reading = ""
    rating = f"{label} · {item['score']:.0f}/100"
    if item["origin"] == "page" and item["word_count"]:
        reading = f" · {max(1, math.ceil(item['word_count'] / 220))} min de lecture"
    if item["summary"]:
        lines = "".join(f'<div style="margin:0 0 5px;">{esc(s)}</div>' for s in item["summary"])
    else:
        lines = '<div style="color:#98a2b3;">Résumé indisponible : contenu non extractible.</div>'
    note = ('<div style="font-size:11px;color:#98a2b3;">Résumé établi à partir du flux RSS.</div>'
            if item["origin"] == "flux" else "")
    links = f'<a href="{esc(item["url"])}" style="color:{color};font-weight:bold;">Lire l’article →</a>'
    if item["language"] != "fr":
        links += f' &nbsp; <a href="{esc(translation_url(item["url"]))}" style="color:#667085;">Traduire en français</a>'
    return row(
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="border:1px solid #e4e7ec;border-left:4px solid {color};border-radius:8px;">'
        f'<tr><td style="padding:14px 16px;{FONT}">'
        f'<div style="margin-bottom:7px;">{badge(rating, fg, bg)} '
        f'{badge(item["language"].upper(), "#344054", "#f2f4f7")}</div>'
        f'<a href="{esc(item["url"])}" style="font-size:16px;font-weight:bold;color:#101828;'
        f'text-decoration:none;">{esc(item["title"])}</a>'
        f'<div style="font-size:12px;color:#667085;margin:4px 0 10px;">{esc(item["source"])} · {date}{reading}</div>'
        f'<div lang="{esc(item["language"])}" style="font-size:14px;line-height:1.5;color:#344054;">{lines}</div>{note}'
        f'<div style="font-size:11px;color:#98a2b3;margin:8px 0;">{esc(item["justification"])}</div>'
        f'<div style="font-size:13px;">{links}</div></td></tr></table>', "0 28px 12px")


def render(digest, events, takeaways, now, stats):
    selected = [x for group in digest.values() for x in group]
    average = round(sum(x["score"] for x in selected) / len(selected)) if selected else 0
    essential = sum(importance(x["score"])[0] == "Essentiel" for x in selected)

    out = ['<!doctype html><html lang="fr"><head><meta charset="utf-8">'
           '<meta name="viewport" content="width=device-width,initial-scale=1">'
           '<title>Veille Géomatique, IA &amp; Data</title></head>'
           '<body style="margin:0;padding:0;background:#eef1f6;">'
           '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#eef1f6">'
           '<tr><td align="center" style="padding:20px 8px;">'
           '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" '
           'style="max-width:680px;background:#ffffff;">']
    out.append(
        f'<tr><td bgcolor="#14344d" style="padding:30px 28px;{FONT}">'
        f'<div style="font-size:12px;letter-spacing:2px;color:#8fd3c4;">VEILLE HEBDOMADAIRE</div>'
        f'<div style="font-size:26px;font-weight:bold;color:#ffffff;margin:6px 0;">Géomatique, IA &amp; Data</div>'
        f'<div style="font-size:13px;color:#c9d6e2;">Édition du {now:%d/%m/%Y} · {DAYS_BACK} jours de collecte</div>'
        f'</td></tr>')
    out.append(row('<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
                   + kpi(len(selected), "articles retenus") + kpi(stats.get("candidats_bruts", 0), "candidats analysés")
                   + kpi(essential, "essentiels") + kpi(f"{average}/100", "score moyen")
                   + "</tr></table>", "16px 24px 0"))

    out.append(heading("Les 3 points à retenir"))
    if not takeaways:
        out.append(row("Aucun nouvel article cette semaine."))
    for rank, item in enumerate(takeaways, 1):
        first = item["summary"][0] if item["summary"] else ""
        out.append(row(
            f'<div style="background:#f4f6fb;border-radius:8px;padding:12px 16px;">'
            f'<a href="{esc(item["url"])}" style="font-weight:bold;color:#14344d;text-decoration:none;">'
            f'{rank}. {esc(item["title"])}</a>'
            f'<div style="font-size:13px;color:#475467;margin-top:4px;">{esc(first)}</div>'
            f'<div style="font-size:11px;color:#98a2b3;margin-top:4px;">{esc(item["source"])} · '
            f'{item["score"]:.0f}/100</div></div>', "0 28px 8px"))

    for section, items in digest.items():
        if not items:
            continue
        color = SECTIONS[section]["color"]
        out.append(heading(f"{section} ({len(items)})", color))
        out.extend(card(x, color) for x in sorted(items, key=lambda x: x["score"], reverse=True))

    if selected:
        out.append(heading("La semaine en chiffres"))
        title = '<div style="font-size:13px;font-weight:bold;margin:12px 0 6px;">{}</div>'
        colors = {name: cfg["color"] for name, cfg in SECTIONS.items()}
        languages = Counter(x["language"].upper() for x in selected)
        out.append(row(
            title.format("Par thématique") + bars(Counter(x["section"] for x in selected), colors)
            + title.format("Principales sources") + bars(Counter(x["source"] for x in selected))
            + title.format("Par langue") + bars(languages)
            + f'<div style="font-size:12px;color:#667085;margin-top:12px;">Résumés : '
              f'{stats.get("origine_page", 0)} depuis le contenu complet, {stats.get("origine_flux", 0)} '
              f'depuis le flux, {stats.get("origine_aucun", 0)} indisponible(s). '
              f'Déjà envoyés et écartés : {stats.get("deja_envoyes", 0)}.</div>'))

    if events:
        out.append(heading("Événements annoncés"))
        for x in events:
            published = f"{x['date']:%d/%m/%Y}" if x["date_known"] else "date inconnue"
            out.append(row(
                f'<a href="{esc(x["url"])}" style="font-weight:bold;color:#205d7a;">{esc(x["title"])}</a>'
                f'<div style="font-size:12px;color:#667085;">{esc(x["source"])} · annonce publiée : {published} '
                f'— date de l’événement à vérifier</div>', "0 28px 10px"))

    out.append(heading("Agendas permanents"))
    out.append(row(" &nbsp;·&nbsp; ".join(
        f'<a href="{esc(u)}" style="color:#205d7a;">{esc(n)}</a>' for n, u in EVENT_LINKS)))
    out.append(row(
        '<div style="border-top:1px solid #e4e7ec;padding-top:12px;font-size:11px;color:#98a2b3;">'
        'Résumés extractifs : phrases tirées des textes d’origine, parfois raccourcies. '
        'Le score d’importance est un indicateur automatique (mots-clés, fraîcheur, source, longueur). '
        'Vérifiez les informations auprès des sources.</div>', "24px 28px"))
    out.append("</table></td></tr></table></body></html>")
    return "".join(out), len(selected) + len(events)


def render_text(digest, events):
    """Version texte brut, pour les messageries sans HTML."""
    out = ["VEILLE GÉOMATIQUE, IA & DATA"]
    for section, items in digest.items():
        if items:
            out.append(f"\n== {section} ==")
            for x in items:
                out.append(f"\n[{x['score']:.0f}/100] {x['title']}\n{x['url']}")
                out.extend(x["summary"])
    if events:
        out.append("\n== Événements annoncés ==")
        out.extend(f"{x['title']}\n{x['url']}" for x in events)
    return "\n".join(out)


# ---------------------------------------------------------------- Envoi et exécution
def send_mail(body, text, total, now):
    required = ["SMTP_HOST", "SMTP_USER", "SMTP_PASS"]
    missing = [x for x in required if not os.getenv(x)]
    if missing:
        raise RuntimeError("Variables SMTP manquantes : " + ", ".join(missing))
    recipients = [a.strip() for a in (MAIL_TO or os.getenv("SMTP_USER")).split(",") if a.strip()]
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Veille hebdo sur la Géomatique, IA & Data — {now:%d/%m/%Y} ({total} éléments)"
    msg["From"], msg["To"] = os.environ["SMTP_USER"], ", ".join(recipients)
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(body, "html", "utf-8"))
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=30) as smtp:
        smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
        smtp.sendmail(os.environ["SMTP_USER"], recipients, msg.as_string())
        log.info("Mail envoyé à %d destinataire(s)", len(recipients))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="génère le HTML sans envoyer")
    parser.add_argument("--ignore-history", action="store_true", help="ignore l'historique des envois")
    parser.add_argument("--refresh-summaries", action="store_true", help="recalcule les résumés mémorisés")
    parser.add_argument("--debug", action="store_true", help="active les logs détaillés")
    args = parser.parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)
    if trafilatura is None:
        log.warning("trafilatura absent : résumés limités au texte des flux (pip install trafilatura)")

    now = utcnow()
    since = now - dt.timedelta(days=DAYS_BACK)
    con = db()
    run_id = con.execute("INSERT INTO runs(started_at,dry_run,status) VALUES(?,?,?)",
                         (now.isoformat(), int(args.dry_run), "running")).lastrowid
    con.commit()
    stats = Counter()

    try:
        raw = collect_sources(since)
        stats["candidats_bruts"] = len(raw)

        unique, urls, titles = [], set(), set()
        for x in raw:
            title_key = norm(x["title"])
            if x["url"] in urls or title_key in titles:
                stats["doublons_internes"] += 1
                continue
            urls.add(x["url"])
            titles.add(title_key)
            if not args.ignore_history and already_sent(con, x):
                stats["deja_envoyes"] += 1
                continue
            x["language"] = x.get("language") or detect_language(x["title"] + " " + x.get("abstract", ""))
            unique.append(x)
        stats["candidats_a_evaluer"] = len(unique)

        # Présélection sur titre + chapô, puis extraction des seuls articles retenus
        digest = assign_sections_equitably(unique, now)
        selected = [x for group in digest.values() for x in group]
        stats["acceptes"] = len(selected)
        add_summaries(con, selected, args.refresh_summaries, stats)
        for item in selected:
            score_item(item, now)  # score final, avec le contenu extrait

        events = collect_events(raw)
        body, total = render(digest, events, build_takeaways(selected), now, stats)
        Path("apercu_veille.html").write_text(body, encoding="utf-8")
        log.info("Aperçu HTML écrit : apercu_veille.html | Total éléments retenus : %s", total)
        size_kb = len(body.encode("utf-8")) / 1024
        if size_kb > 100:
            log.warning("Mail de %.0f Ko : Gmail tronque au-delà d'environ 102 Ko (réduisez les quotas).", size_kb)

        if args.dry_run:
            log.info("DRY-RUN : aucun mail envoyé.")
        else:
            send_mail(body, render_text(digest, events), total, now)
            if not args.ignore_history:
                mark_sent(con, selected, utcnow().isoformat())

        con.execute("UPDATE runs SET finished_at=?,stats_json=?,status=? WHERE id=?",
                    (utcnow().isoformat(), json.dumps(dict(stats), ensure_ascii=False),
                     "dry-run" if args.dry_run else "sent", run_id))
        con.commit()
    except Exception as exc:
        con.execute("UPDATE runs SET finished_at=?,status=? WHERE id=?",
                    (utcnow().isoformat(), "error: " + str(exc)[:400], run_id))
        con.commit()
        raise
    finally:
        con.close()


if __name__ == "__main__":
    main()
