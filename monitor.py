
import json
import hashlib
import time
from pathlib import Path
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup


AIRPORTS = [
    {
        "name": "Gatwick",
        "url": "https://www.gatwickairport.com/passenger-guides/security.html",
        "baseline_ml": 2000
    },
    {
        "name": "Heathrow",
        "url": "https://www.heathrow.com/at-the-airport/security-and-baggage/hand-baggage-and-liquids#liquids",
        "baseline_ml": 2000
    },
    {
        "name": "Stansted",
        "url": "https://www.stanstedairport.com/help/security/",
        "baseline_ml": 100
    },
    {
        "name": "Manchester",
        "url": "https://www.manchesterairport.co.uk/help/security/",
        "baseline_ml": 100
    },
    {
        "name": "Edinburgh",
        "url": "https://www.edinburghairport.com/prepare/airport-security/liquids-food-items-electricals",
        "baseline_ml": 2000
    }
]

DATA_DIR = Path("data")
SNAPSHOT_DIR = DATA_DIR / "snapshots"
STATUS_FILE = DATA_DIR / "status.json"


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def clean_page(html):
    soup = BeautifulSoup(html, "html.parser")

    for element in soup([
        "script", "style", "noscript", "svg",
        "header", "footer", "nav"
    ]):
        element.decompose()

    text = soup.get_text(separator=" ", strip=True)
    return " ".join(text.split())


def monitor_airport(airport, previous):
    name = airport["name"]
    snapshot_file = SNAPSHOT_DIR / f"{name.lower()}.txt"

    previous_hash = previous.get("content_hash")
    checked_at = now_utc()

    result = {
        "airport": name,
        "url": airport["url"],
        "baseline_ml": airport["baseline_ml"],
        "checked_at_utc": checked_at,
        "check_status": "failed",
        "change_detected": False,
        "change_type": "check_failed",
        "content_hash": previous_hash,
        "error": None
    }

    try:
        response = requests.get(
            airport["url"],
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "Accept-Language": "en-GB,en;q=0.9",
                "Accept-Encoding": "gzip, deflate"
            },
            timeout=30
        )

        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "")

        if "html" not in content_type.lower():
            raise ValueError("Website did not return HTML content")

        page_text = clean_page(response.text)

        if len(page_text) < 200:
            raise ValueError("Website returned too little readable page text")

        content_hash = hashlib.sha256(
            page_text.encode("utf-8")
        ).hexdigest()

        if previous_hash is None:
            change_type = "baseline_created"
            change_detected = False
        elif content_hash != previous_hash:
            change_type = "page_content_changed"
            change_detected = True
        else:
            change_type = "no_change"
            change_detected = False

        snapshot_file.write_text(page_text, encoding="utf-8")

        result.update({
            "check_status": "success",
            "change_detected": change_detected,
            "change_type": change_type,
            "content_hash": content_hash,
            "error": None
        })

    except requests.exceptions.Timeout:
        result["error"] = "Website request timed out"

    except requests.exceptions.HTTPError as error:
        result["error"] = f"HTTP error: {error}"

    except requests.exceptions.RequestException as error:
        result["error"] = f"Website request failed: {error}"

    except Exception as error:
        result["error"] = str(error)

    return result


def main():
    DATA_DIR.mkdir(exist_ok=True)
    SNAPSHOT_DIR.mkdir(exist_ok=True)

    if STATUS_FILE.exists():
        try:
            old_data = json.loads(
                STATUS_FILE.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError):
            old_data = {}
    else:
        old_data = {}

    previous_results = {
        item.get("airport"): item
        for item in old_data.get("airports", [])
    }

    results = []

    for airport in AIRPORTS:
        print(f"Checking {airport['name']}...")

        previous = previous_results.get(
            airport["name"], {}
        )

        result = monitor_airport(airport, previous)
        results.append(result)

        print(
            f"{airport['name']}: "
            f"{result['check_status']} - "
            f"{result['change_type']}"
        )

        if result["error"]:
            print(f"Error: {result['error']}")

        time.sleep(2)

    output = {
        "generated_at_utc": now_utc(),
        "airports": results
    }

    STATUS_FILE.write_text(
        json.dumps(output, indent=2),
        encoding="utf-8"
    )

    print("CabinClear monitoring completed.")


if __name__ == "__main__":
    main()
