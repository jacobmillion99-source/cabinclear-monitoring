"""
CabinClear airport monitoring.

For each airport this script keeps a "baseline": the paragraphs of the
official page that mention liquids or electrical items, as last accepted by a
person. Each run compares the live page with that baseline and reports one of:

    unchanged         the same paragraphs and supporting sentences are there
    changed           something was added, removed or reworded
    could_not_check   the page could not be read

It does not interpret rules, and it NEVER writes to data/airport_rules.json.
Approved rules and "Last verified" dates are only ever edited by a person.

To accept a change after reviewing it, run the workflow by hand and choose the
airport (this sets the ACCEPT_AIRPORT environment variable).
"""

import json
import os
import re
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup, NavigableString


DATA_DIR = Path("data")
RULES_FILE = DATA_DIR / "airport_rules.json"      # read only
WATCH_FILE = DATA_DIR / "watch_list.json"         # read only
STATUS_FILE = DATA_DIR / "status.json"
BASELINE_DIR = DATA_DIR / "baseline"
LATEST_DIR = DATA_DIR / "latest"
CHANGE_LOG_FILE = DATA_DIR / "change_log.json"

TOPICS = {
    "liquids": re.compile(
        r"\bliquids?\b|\d\s?(?:ml|millilit|litres?\b|liters?\b)"
        r"|\b(?:one|two) litres?\b|double[- ]walled"
        r"|(?:metal|insulated) (?:bottle|container)",
        re.IGNORECASE,
    ),
    "electronics": re.compile(
        r"laptop|\bipads?\b|\bkindles?\b|\belectronics\b"
        r"|(?:electrical|electronic) (?:item|device|equipment)"
        r"|large (?:electrical|electronic)",
        re.IGNORECASE,
    ),
}

BLOCK_TAGS = [
    "address", "article", "aside", "blockquote", "br", "button", "caption",
    "dd", "details", "div", "dl", "dt", "figcaption", "figure", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "main", "ol", "p",
    "section", "summary", "table", "tbody", "td", "th", "thead", "tr", "ul",
]

BREAK = "\u241e"  # marks where one paragraph ends and the next begins

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def make_slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def read_json(path, default):
    """Read a JSON file. A damaged file stops the run rather than being replaced."""
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def normalise(text):
    """Ignore differences that do not change meaning (case, spacing, quote style)."""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\ufeff", "").replace("\u200b", "")
    text = " ".join(text.split()).casefold()
    return re.sub(r" ([.,;:!?])", r"\1", text)


def page_blocks(html):
    """Split a page into its paragraphs, list items and table cells."""
    soup = BeautifulSoup(html, "html.parser")

    for element in soup(["script", "style", "noscript", "svg",
                         "header", "footer", "nav"]):
        element.decompose()

    for element in soup.find_all(BLOCK_TAGS):
        element.insert_before(NavigableString(BREAK))
        element.insert_after(NavigableString(BREAK))

    text = soup.get_text(separator=" ")
    blocks = (" ".join(part.split()) for part in text.split(BREAK))
    return [block for block in blocks if block]


def relevant_blocks(blocks, pattern):
    found = {}
    for block in blocks:
        if pattern.search(block):
            found.setdefault(normalise(block), block)
    return list(found.values())


def read_page(url):
    """Fetch a page and pull out what we watch. Raises if it cannot be trusted."""
    response = requests.get(url, headers=REQUEST_HEADERS, timeout=30)
    response.raise_for_status()

    if "html" not in response.headers.get("Content-Type", "").lower():
        raise ValueError("The website did not return a web page")

    # response.content lets BeautifulSoup work out the character set itself.
    blocks = page_blocks(response.content)
    full_text = " ".join(blocks)

    if len(full_text) < 200:
        raise ValueError("The page had too little readable text")

    topics = {name: relevant_blocks(blocks, pattern)
              for name, pattern in TOPICS.items()}

    if not any(topics.values()):
        raise ValueError(
            "The page loaded but had nothing about liquids or electrical items "
            "(it may be a blocking page or have been moved)"
        )

    return full_text, topics


def check_quotes(full_text, quotes):
    haystack = normalise(full_text)
    return {
        topic: [{"text": q, "found": normalise(q) in haystack}
                for q in quotes.get(topic, [])]
        for topic in TOPICS
    }


def compare(baseline, latest):
    """What was added or removed, per topic, since the accepted baseline."""
    differences = {}
    for topic in TOPICS:
        old = {normalise(b): b for b in baseline["topics"].get(topic, [])}
        new = {normalise(b): b for b in latest["topics"].get(topic, [])}
        added = [text for key, text in new.items() if key not in old]
        removed = [text for key, text in old.items() if key not in new]
        if added or removed:
            differences[topic] = {"added": added, "removed": removed}

    # A supporting sentence that has gone, and was not already accepted as gone.
    accepted_missing = set(baseline.get("accepted_missing", []))
    missing = [
        quote["text"]
        for topic in TOPICS
        for quote in latest["quotes"][topic]
        if not quote["found"] and quote["text"] not in accepted_missing
    ]
    return differences, missing


def accept_change(name):
    """A person has reviewed the latest text: make it the new baseline."""
    slug = make_slug(name)
    latest = read_json(LATEST_DIR / f"{slug}.json", None)

    if latest is None:
        print(f"Nothing to accept yet for {name}.")
        return

    write_json(BASELINE_DIR / f"{slug}.json", {
        "airport": name,
        "saved_at_utc": now_utc(),
        "saved_by": "manual",
        "topics": latest["topics"],
        "accepted_missing": [
            quote["text"]
            for topic in TOPICS
            for quote in latest["quotes"][topic]
            if not quote["found"]
        ],
    })
    print(f"Accepted the latest page text for {name}. "
          "Your approved rules were not changed.")


def monitor_airport(airport, quotes, previous):
    name = airport["airport"]
    slug = make_slug(name)
    checked = now_utc()

    result = {
        "airport": name,
        "url": airport["source"],
        "checked_at_utc": checked,
        "last_success_at_utc": previous.get("last_success_at_utc"),
        "check_status": "failed",
        "result": "could_not_check",
        "changed_since_utc": previous.get("changed_since_utc"),
        "differences": previous.get("differences", {}),
        "missing_quotes": previous.get("missing_quotes", []),
        "quotes": previous.get("quotes", {}),
        "baseline_saved_at_utc": previous.get("baseline_saved_at_utc"),
        "error": None,
    }

    try:
        full_text, topics = read_page(airport["source"])
    except requests.exceptions.Timeout:
        result["error"] = "The website took too long to respond"
        return result
    except (requests.exceptions.RequestException, ValueError) as error:
        result["error"] = str(error)
        return result

    latest = {
        "airport": name,
        "checked_at_utc": checked,
        "topics": topics,
        "quotes": check_quotes(full_text, quotes),
    }

    baseline_file = BASELINE_DIR / f"{slug}.json"
    baseline = read_json(baseline_file, None)
    first_check = baseline is None

    if first_check:
        baseline = {
            "airport": name,
            "saved_at_utc": checked,
            "saved_by": "first automatic check",
            "topics": topics,
            "accepted_missing": [],
        }
        write_json(baseline_file, baseline)

    differences, missing = compare(baseline, latest)

    # Only rewrite the saved page text when it differs, to keep history clean.
    latest_file = LATEST_DIR / f"{slug}.json"
    saved = read_json(latest_file, {})
    if (saved.get("topics"), saved.get("quotes")) != (topics, latest["quotes"]):
        write_json(latest_file, latest)

    changed = bool(differences or missing)

    result.update({
        "check_status": "success",
        "result": "changed" if changed else "unchanged",
        "first_check": first_check,
        "last_success_at_utc": checked,
        "changed_since_utc": (
            (previous.get("changed_since_utc") or checked) if changed else None
        ),
        "differences": differences,
        "missing_quotes": missing,
        "quotes": latest["quotes"],
        "baseline_saved_at_utc": baseline["saved_at_utc"],
    })

    # Log each new change once, not every day that it remains unreviewed.
    is_new = (differences, missing) != (
        previous.get("differences", {}), previous.get("missing_quotes", []))
    if changed and is_new:
        log = read_json(CHANGE_LOG_FILE, {"changes": []})
        log["changes"].append({
            "airport": name,
            "detected_at_utc": checked,
            "differences": differences,
            "missing_quotes": missing,
        })
        write_json(CHANGE_LOG_FILE, log)

    return result


def main():
    airports = read_json(RULES_FILE, {}).get("airports", [])
    if not airports:
        raise ValueError("No airports found in data/airport_rules.json")

    watch = read_json(WATCH_FILE, {})
    old_status = read_json(STATUS_FILE, {})
    previous = {item.get("airport"): item
                for item in old_status.get("airports", [])}

    accept = os.environ.get("ACCEPT_AIRPORT", "").strip()
    if accept and accept != "none":
        if accept not in [a["airport"] for a in airports]:
            raise ValueError(f"Unknown airport: {accept}")
        accept_change(accept)

    results = []
    for airport in airports:
        name = airport["airport"]
        try:
            result = monitor_airport(
                airport, watch.get(name, {}), previous.get(name, {}))
        except Exception as error:  # one airport must not stop the others
            result = {
                **previous.get(name, {}),
                "airport": name,
                "url": airport.get("source"),
                "checked_at_utc": now_utc(),
                "check_status": "failed",
                "result": "could_not_check",
                "error": f"Unexpected problem: {error}",
            }
        results.append(result)
        print(f"{name}: {result['result']}"
              + (f" ({result['error']})" if result.get("error") else ""))
        time.sleep(2)

    write_json(STATUS_FILE, {
        "generated_at_utc": now_utc(),
        "airports": results,
    })


if __name__ == "__main__":
    main()
