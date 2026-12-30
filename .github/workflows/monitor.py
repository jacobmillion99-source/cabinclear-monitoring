
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

AIRPORTS = [
    {
        "name": "Gatwick",
        "url": "https://www.gatwickairport.com/passenger-guides/security.html",
        "baseline_ml": 2000,
    },
    {
        "name": "Heathrow",
        "url": "https://www.heathrow.com/at-the-airport/security-and-baggage/hand-baggage-and-liquids#liquids",
        "baseline_ml": 2000,
    },
    {
        "name": "Stansted",
        "url": "https://www.stanstedairport.com/help/security/",
        "baseline_ml": 100,
    },
    {
        "name": "Manchester",
        "url": "https://www.manchesterairport.co.uk/help/security/",
        "baseline_ml": 100,
    },
    {
        "name": "Edinburgh",
        "url": "https://www.edinburghairport.com/prepare/airport-security/liquids-food-items-electricals",
        "baseline_ml": 2000,
    },
]

DATA_DIR = Path("data")
SNAPSHOT_DIR = DATA_DIR / "snapshots"
STATUS_FILE = DATA_DIR / "status.json"

HEADERS = {
    "User-Agent": "CabinClearMonitoring/1.0 (airport guidance change monitor)"
}


def clean_page(html):
    soup = BeautifulSoup(html, "html.parser")

    for element in soup([
        "script", "style", "noscript", "svg",
        "header", "footer", "nav"
    ]):
        element.decompose()

    text = soup.get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8"
    )


def monitor_airport(airport, previous):
    now = datetime.now(timezone.utc).isoformat()
    name = airport["name"]
    safe_name = re.sub(r"[^a-z0-9]+", "-", name.lower())
    snapshot_path = SNAPSHOT_DIR / f"{safe_name}.txt"

    result = {
        "airport": name,
        "url": airport["url"],
        "baseline_ml": airport["baseline_ml"],
        "checked_at_utc": now,
        "check_status": "failed",
        "change_detected": None,
        "change_type": None,
        "error": None,
    }

    try:
        response = requests.get(
            airport["url"],
            headers=HEADERS,
            timeout=30,
        )
        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "")
        if "html" not in content_type.lower():
            raise ValueError(
                f"Unexpected content type: {content_type}"
            )

        text = clean_page(response.text)

        if len(text) < 200:
            raise ValueError("Page returned too little readable text")

        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        old_digest = previous.get("content_hash")

        if old_digest is None:
            change_detected = False
            change_type = "baseline_created"
        else:
            change_detected = digest != old_digest
            change_type = (
                "page_content_changed"
                if change_detected
                else "no_change"
            )

        snapshot_path.write_text(text, encoding="utf-8")

        result.update({
            "check_status": "success",
            "change_detected": change_detected,
            "change_type": change_type,
            "content_hash": digest,
            "error": None,
        })

    except Exception as error:
        result["error"] = str(error)

    return result


def main():
    DATA_DIR.mkdir(exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)

    old_status = {}
    if STATUS_FILE.exists():
        try:
            old_data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            old_status = {
                item["airport"]: item
                for item in old_data.get("airports", [])
            }
        except (ValueError, KeyError, TypeError):
            print("Previous status file could not be read.")

    results = []

    for airport in AIRPORTS:
        previous = old_status.get(airport["name"], {})
        result = monitor_airport(airport, previous)
        results.append(result)

        print(
            airport["name"],
            result["check_status"],
            result["change_type"],
            result["error"] or "",
        )

        time.sleep(2)

    save_json(STATUS_FILE, {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "airports": results,
    })


if __name__ == "__main__":
    main()
