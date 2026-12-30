
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup


# --------------------------------------------------
# AIRPORT CONFIGURATION
# --------------------------------------------------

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


# --------------------------------------------------
# FILE LOCATIONS
# --------------------------------------------------

DATA_DIR = Path("data")
SNAPSHOT_DIR = DATA_DIR / "snapshots"
STATUS_FILE = DATA_DIR / "status.json"


# --------------------------------------------------
# WEBSITE REQUEST SETTINGS
# --------------------------------------------------

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; "
        "CabinClearMonitoring/1.0; "
        "+https://github.com/)"
    )
}

REQUEST_TIMEOUT = 30
DELAY_BETWEEN_REQUESTS = 2


# --------------------------------------------------
# TEXT CLEANING
# --------------------------------------------------

def clean_page(html):
    """
    Extract readable text from an HTML page.
    Removes common elements that are not page content.
    """

    soup = BeautifulSoup(html, "html.parser")

    for element in soup([
        "script",
        "style",
        "noscript",
        "svg",
        "header",
        "footer",
        "nav",
    ]):
        element.decompose()

    text = soup.get_text(" ", strip=True)

    # Normalise whitespace
    text = re.sub(r"\s+", " ", text).strip()

    return text


# --------------------------------------------------
# JSON SAVING
# --------------------------------------------------

def save_json(path, data):
    """
    Save data as a formatted JSON file.
    """

    path.parent.mkdir(parents=True, exist_ok=True)

    path.write_text(
        json.dumps(
            data,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )


# --------------------------------------------------
# AIRPORT MONITORING
# --------------------------------------------------

def monitor_airport(airport, previous):
    """
    Check one airport website.

    If the page is successfully downloaded:
      - Clean its text.
      - Calculate a content fingerprint.
      - Compare it with the previous successful check.
      - Save the latest snapshot.

    If the check fails:
      - Record the failure.
      - Preserve the previous successful fingerprint.
    """

    now = datetime.now(timezone.utc).isoformat()

    name = airport["name"]

    safe_name = re.sub(
        r"[^a-z0-9]+",
        "-",
        name.lower()
    )

    snapshot_path = (
        SNAPSHOT_DIR / f"{safe_name}.txt"
    )

    # Start with previous successful data.
    # This is important if the current request fails.
    previous_hash = previous.get("content_hash")

    result = {
        "airport": name,
        "url": airport["url"],
        "baseline_ml": airport["baseline_ml"],
        "checked_at_utc": now,
        "check_status": "failed",
        "change_detected": None,
        "change_type": None,
        "content_hash": previous_hash,
        "error": None,
    }

    try:
        response = requests.get(
            airport["url"],
            headers=HEADERS,
            timeout=REQUEST_TIMEOUT,
        )

        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type",
            ""
        )

        if "html" not in content_type.lower():
            raise ValueError(
                f"Unexpected content type: {content_type}"
            )

        # Extract readable page content.
        text = clean_page(response.text)

        if len(text) < 200:
            raise ValueError(
                "Page returned too little readable text"
            )

        # Calculate a fingerprint of the page text.
        digest = hashlib.sha256(
            text.encode("utf-8")
        ).hexdigest()

        # Compare against the previous successful check.
        if previous_hash is None:
            change_detected = False
            change_type = "baseline_created"

        else:
            change_detected = digest != previous_hash

            if change_detected:
                change_type = "page_content_changed"
            else:
                change_type = "no_change"

        # Save latest successful text snapshot.
        SNAPSHOT_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        snapshot_path.write_text(
            text,
            encoding="utf-8"
        )

        # Update successful result.
        result.update({
            "check_status": "success",
            "change_detected": change_detected,
            "change_type": change_type,
            "content_hash": digest,
            "error": None,
        })

    except requests.exceptions.Timeout:
        result["error"] = "Website request timed out"

    except requests.exceptions.HTTPError as error:
        result["error"] = (
            f"Website returned HTTP error: {error}"
        )

    except requests.exceptions.RequestException as error:
        result["error"] = (
            f"Website connection failed: {error}"
        )

    except Exception as error:
        result["error"] = str(error)

    return result


# --------------------------------------------------
# MAIN MONITORING PROCESS
# --------------------------------------------------

def main():

    print("Starting CabinClear airport monitoring")

    DATA_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    SNAPSHOT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    # Load previous monitoring results.
    old_status = {}

    if STATUS_FILE.exists():

        try:
            old_data = json.loads(
                STATUS_FILE.read_text(
                    encoding="utf-8"
                )
            )

            old_status = {
                item["airport"]: item
                for item in old_data.get(
                    "airports",
                    []
                )
            }

        except (
            ValueError,
            KeyError,
            TypeError
        ):

            print(
                "Warning: Previous status file "
                "could not be read."
            )

    results = []

    # Check each airport.
    for airport in AIRPORTS:

        print(
            f"Checking {airport['name']}..."
        )

        previous = old_status.get(
            airport["name"],
            {}
        )

        result = monitor_airport(
            airport,
            previous
        )

        results.append(result)

        print(
            f"Airport: {result['airport']}"
        )

        print(
            f"Status: {result['check_status']}"
        )

        print(
            f"Change: {result['change_type']}"
        )

        if result["error"]:
            print(
                f"Error: {result['error']}"
            )

        print("-" * 40)

        time.sleep(
            DELAY_BETWEEN_REQUESTS
        )

    # Save the latest monitoring results.
    final_data = {
        "generated_at_utc": (
            datetime.now(timezone.utc).isoformat()
        ),
        "airports": results,
    }

    save_json(
        STATUS_FILE,
        final_data
    )

    # Print a final summary.
    successful = sum(
        1 for item in results
        if item["check_status"] == "success"
    )

    failed = sum(
        1 for item in results
        if item["check_status"] == "failed"
    )

    changed = sum(
        1 for item in results
        if item["change_detected"] is True
    )

    print()
    print("CABINCLEAR MONITORING COMPLETE")
    print("-" * 40)
    print(f"Total airports: {len(results)}")
    print(f"Successful checks: {successful}")
    print(f"Failed checks: {failed}")
    print(f"Changes detected: {changed}")
    print("-" * 40)


# --------------------------------------------------
# START PROGRAM
# --------------------------------------------------

if __name__ == "__main__":
    main()
