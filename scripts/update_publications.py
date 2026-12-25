#!/usr/bin/env python3
"""Add new publications to publications.js from Crossref.

Runs monthly from .github/workflows/update-publications.yml. Standard library only.

* Existing entries in publications.js are never rewritten, so hand edits are safe.
  One exception: a listed preprint is replaced when the same title comes out as a
  paper or chapter.
* To keep something off the site, put its DOI in scripts/ignore-dois.txt and delete
  its entry from publications.js.
* Google Scholar is not read: it does not allow automated access.
"""
import datetime
import difflib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAMILY, GIVEN = "elufisan", "temidayo"
ORCID = "0000-0001-9445-0229"
SAME_TITLE = 0.88
TYPES = {"journal-article": "paper", "proceedings-article": "paper",
         "book-chapter": "chapter", "posted-content": "preprint"}
# Wiley registers some handbook chapters as "other"; those have a DOI ending ".chNN".
CHAPTER_DOI = re.compile(r"\.ch\d+$")
SKIP_TITLE = re.compile(r"^(correction|corrigendum|erratum|retraction|author correction)\b", re.I)
WARN = []


def fetch(params):
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": "elufisantemidayo.com publications updater (https://elufisantemidayo.com)"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)["message"]["items"]
        except Exception as e:
            if attempt == 3:
                sys.exit(f"Crossref could not be read, nothing changed: {e}")
            time.sleep(10 * (attempt + 1))


def fold(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def plain(s):
    s = " ".join(html.unescape(re.sub(r"<[^>]+>", "", html.unescape(s or ""))).split())
    return s.replace("( ", "(").replace(" )", ")")


def key(title):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", fold(plain(title))).split())


def same(a, b):
    return a == b or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() >= SAME_TITLE


def who(a):
    """'me' for a sure match, 'maybe' when only initials are given, else None."""
    fam, given = fold(a.get("family") or a.get("name")), fold(a.get("given"))
    if (a.get("ORCID") or "").endswith(ORCID):
        return "me"
    if FAMILY not in fam and FAMILY not in given:
        return None
    if GIVEN in fam + " " + given:
        return "me"
    rest = re.sub(r"[^a-z]", "", (fam + given).replace(FAMILY, ""))
    return "maybe" if rest in ("t", "to") else None


def author_name(a):
    if who(a):
        return "<b>Elufisan TO</b>"
    fam, given = plain(a.get("family") or a.get("name")), plain(a.get("given"))
    if fam.isupper():
        fam = fam.title()
    initials = "".join(w[0].upper() for w in re.split(r"[\s.\-]+", given) if w)
    return html.escape(f"{fam} {initials}".strip(), quote=False)


def to_entry(item):
    doi = item["DOI"].lower()
    kind = TYPES.get(item["type"]) or ("chapter" if CHAPTER_DOI.search(doi) else None)
    title = plain((item.get("title") or [""])[0])
    year = ((item.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    if not (kind and title and year) or SKIP_TITLE.match(title):
        return None
    if kind == "paper" and re.search(r"\breview\b|meta-analysis", title, re.I):
        kind = "review"
    venue = plain((item.get("container-title") or [""])[0])
    if not venue:
        venue = plain(((item.get("institution") or [{}])[0]).get("name")) or plain(item.get("publisher"))
    if kind == "chapter":
        venue += " (book chapter)"
    elif item.get("volume") and kind != "preprint":
        venue += f" {item['volume']}" + (f"({item['issue']})" if item.get("issue") else "")
        pages = item.get("page") or item.get("article-number")
        venue += f":{pages}" if pages else ""
    return {"y": year, "type": kind, "venue": html.escape(venue, quote=False),
            "title": html.escape(title, quote=False),
            "authors": ", ".join(author_name(a) for a in item["author"]) + ".", "doi": doi}


def render(e):
    q = lambda s: json.dumps(s, ensure_ascii=False)
    return (f'  {{ y: {e["y"]}, type: {q(e["type"])}, venue: {q(e["venue"])},\n'
            f'    title: {q(e["title"])},\n    authors: {q(e["authors"])},\n    doi: {q(e["doi"])} }}')


STR = r'"((?:[^"\\]|\\.)*)"'
ENTRY = re.compile(r'^  \{ y: (\d{4}), type: ' + STR + r'.*?\}(?=,?[ \t]*(?:\r?\n|$))', re.S | re.M)


def read_entries(js):
    out = []
    for m in ENTRY.finditer(js):
        block = m.group(0)
        title = json.loads('"' + re.search(r"title: " + STR, block).group(1) + '"')
        doi = re.search(r"doi: " + STR, block)
        out.append({"y": int(m.group(1)), "type": m.group(2), "key": key(title),
                    "doi": doi.group(1).lower() if doi else None, "text": block})
    if len(out) != len(re.findall(r"\btitle\s*:", js)):
        sys.exit("publications.js has an entry this script cannot read, nothing changed. "
                 "Each entry must start with '  { y: YEAR, type: \"...\"'.")
    return out


ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen").split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def words(n):
    if n >= 100:
        return str(n)
    w = ONES[n] if n < 20 else TENS[n // 10] + ("-" + ONES[n % 10] if n % 10 else "")
    return w.capitalize()


def edit(name, rules):
    path = ROOT / name
    text = path.read_bytes().decode("utf-8")
    for pattern, new in rules:
        text, n = re.subn(pattern, lambda m: m.group(1) + new + m.group(2), text)
        if not n:
            WARN.append(f"{name}: wording changed, so one number there was not updated ({pattern})")
    path.write_bytes(text.encode("utf-8"))


def main():
    today = datetime.date.today()
    found = {}
    for params in ({"query.author": "Elufisan", "rows": 500},
                   {"query.author": "Temidayo Elufisan", "rows": 200},
                   {"filter": f"orcid:{ORCID}", "rows": 200}):
        for item in fetch(params):
            found[item["DOI"].lower()] = item
    sure, maybe = [], []
    for item in found.values():
        marks = {who(a) for a in item.get("author", [])}
        entry = to_entry(item) if marks & {"me", "maybe"} else None
        if entry:
            (sure if "me" in marks else maybe).append(entry)
    if len(sure) < 10:
        sys.exit(f"Crossref returned only {len(sure)} matching works, nothing changed.")

    ignore = {l.split("#")[0].strip().lower()
              for l in (ROOT / "scripts/ignore-dois.txt").read_text("utf-8").splitlines()} - {""}
    js_path = ROOT / "publications.js"
    js = js_path.read_bytes().decode("utf-8")
    listed = read_entries(js)

    def known(e):
        return next((p for p in listed if p["doi"] == e["doi"] or same(p["key"], key(e["title"]))), None)

    added = []
    # Published versions first, so a preprint of the same title is then skipped.
    for e in sorted(sure, key=lambda e: (e["type"] == "preprint", -e["y"], e["doi"])):
        if e["doi"] in ignore:
            continue
        rec = {"y": e["y"], "type": e["type"], "key": key(e["title"]), "doi": e["doi"], "text": render(e)}
        old = known(e)
        if old:
            if old["type"] != "preprint" or e["type"] == "preprint" or old["doi"] == e["doi"]:
                continue
            listed.remove(old)
        at = next((i for i, p in enumerate(listed) if p["y"] <= e["y"]), len(listed))
        listed.insert(at, rec)
        added.append(e)

    if added:
        spans = list(ENTRY.finditer(js))
        js = js[:spans[0].start()] + ",\n".join(p["text"] for p in listed) + js[spans[-1].end():]
        js_path.write_bytes(js.encode("utf-8"))

    # Numbers in the page text, and the version tag that makes browsers fetch the new list.
    total = len(listed)
    reviewed = sum(p["type"] != "preprint" for p in listed)
    years = [p["y"] for p in listed]
    version = [(r'(publications\.js\?v=)[^"]*(")', today.strftime("%Y%m%d"))]
    edit("index.html", [(r'(data-num=")\d+(" data-suffix="pubs")', str(reviewed)),
                        (r"(>)\d+\+( peer-reviewed<)", f"{reviewed // 5 * 5}+")] + version)
    edit("research.html", [(r"(>)[\w-]+( peer-reviewed outputs)", words(reviewed)),
                           (r"(across <em>)[\w-]+(</em> years)", words(max(years) - min(years)).lower())])
    edit("publications.html", [
        (r"(>)[\w-]+( peer-reviewed papers, book chapters, and preprints)", words(total)),
        (r"(Publications · )\d{4} — \d{4}(<)", f"{min(years)} — {max(years)}"),
        (r'(id="pubsChecked">)[^<]*(<)', f"List last checked {today.day} {today:%B %Y}")] + version)

    report = [f"## Publications: {len(added)} added, {total} listed", ""]
    report += [f"- {e['y']} {e['type']}: {e['title']} (https://doi.org/{e['doi']})" for e in added]
    unsure = [e for e in maybe if e["doi"] not in ignore and not known(e)]
    if unsure:
        report += ["", "Not added, because only initials match (add by hand if yours):"]
        report += [f"- {e['y']}: {e['title']} (https://doi.org/{e['doi']})" for e in unsure]
    report += [f"- WARNING: {w}" for w in WARN]
    print("\n".join(report))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("\n".join(report) + "\n")


if __name__ == "__main__":
    main()
