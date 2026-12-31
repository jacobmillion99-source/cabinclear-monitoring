
import json
import hashlib
import time
import re
from pathlib import Path
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup


DATA_DIR = Path("data")
SNAPSHOT_DIR = DATA_DIR / "snapshots"
EXTRACTED_DIR = DATA_DIR / "extracted"

STATUS_FILE = DATA_DIR / "status.json"
RULES_FILE = DATA_DIR / "airport_rules.json"
REVIEW_FILE = DATA_DIR / "review_queue.json"


# Words and phrases used to find relevant passages.
# These identify material for review; they do not prove a rule.
LIQUIDS_TERMS = [
    "liquid",
    "liquids",
    "100ml",
    "100 ml",
    "200ml",
    "200 ml",
    "500ml",
    "500 ml",
    "1 litre",
    "1 liter",
    "2 litre",
    "2 litres",
    "2 liter",
    "2 liters",
    "2,000ml",
    "2000ml",
    "toiletries",
    "clear plastic bag",
    "transparent bag",
    "plastic bag",
    "separate bag",
    "remove from bag",
    "remove from your bag",
    "take out of bag",
    "take out of your bag",
    "remain in your bag",
    "stay inside your hand luggage",
    "screening tray",
    "metal containers",
    "double walled",
    "double-walled"
]

ELECTRONICS_TERMS = [
    "laptop",
    "laptops",
    "notebook computer",
    "tablet",
    "tablets",
    "ipad",
    "kindle",
    "computer",
    "computers",
    "electronic",
    "electronics",
    "electrical",
    "electrical item",
    "electrical items",
    "electronic device",
    "electronic devices",
    "electrical device",
    "electrical devices",
    "large electrical",
    "large electronic",
    "remove from your bag",
    "remove from bags",
    "remove from the bag",
    "take out of your bag",
    "take out of the bag",
    "must be removed",
    "must be taken out",
    "remain in your bag",
    "stay inside your hand luggage",
    "screening tray",
    "security tray"
]

# Additional context that may help identify exceptions.
CONTEXT_TERMS = [
    "terminal",
    "temporary",
    "currently",
    "until further notice",
    "restriction",
    "restricted",
    "security lane",
    "security lanes"
]

CONTEXT_CHARS = 220


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def make_slug(name):
    """Create a safe filename from an airport name."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def load_airports():
    """Load airport names and source URLs from airport_rules.json."""

    if not RULES_FILE.exists():
        raise FileNotFoundError(
            "data/airport_rules.json could not be found"
        )

    data = json.loads(
        RULES_FILE.read_text(encoding="utf-8")
    )

    airports = data.get("airports", [])

    if not airports:
        raise ValueError(
            "No airport records found in airport_rules.json"
        )

    for airport in airports:
        if not airport.get("airport"):
            raise ValueError("An airport record is missing its name")

        if not airport.get("source"):
            raise ValueError(
                f"{airport['airport']} is missing its source URL"
            )

    return airports


def clean_page(html):
    soup = BeautifulSoup(html, "html.parser")

    for element in soup([
        "script", "style", "noscript", "svg",
        "header", "footer", "nav"
    ]):
        element.decompose()

    text = soup.get_text(separator=" ", strip=True)

    return " ".join(text.split())


def extract_passages(page_text, terms):
    """
    Find text around relevant terms.

    These passages are evidence for review, not verified rules.
    """

    lower_text = page_text.lower()
    matches = []

        # Only topic-specific terms trigger extraction.
    # Generic context words such as "terminal" do not
    # trigger passages on their own.
    for term in terms:
        search_from = 0
        term_lower = term.lower()

        while True:
            position = lower_text.find(term_lower, search_from)

            if position == -1:
                break

            start = max(0, position - CONTEXT_CHARS)
            end = min(
                len(page_text),
                position + len(term) + CONTEXT_CHARS
            )

            matches.append((start, end))
            search_from = position + len(term)

    if not matches:
        return []

    # Merge overlapping passages to avoid repeated text.
    matches.sort()
    merged = []

    for start, end in matches:
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)

    passages = []

    for start, end in merged:
        passage = page_text[start:end].strip()

        if passage and passage not in passages:
            passages.append(passage)

    return passages


def save_passages(file_path, airport_name, category, passages):
    """Save extracted passages for later comparison and review."""

    if passages:
        content = "\n\n--- PASSAGE ---\n\n".join(passages)
    else:
        content = (
            "No matching passages were found during this check.\n"
            "This does not mean the airport has no relevant rules."
        )

    header = (
        f"Airport: {airport_name}\n"
        f"Category: {category}\n"
        f"Extracted at UTC: {now_utc()}\n"
        f"Passages found: {len(passages)}\n\n"
    )

    file_path.write_text(
        header + content,
        encoding="utf-8"
    )

def read_previous_passages(file_path):
    """
    Read previously saved passages, excluding the changing timestamp
    and other metadata in the file header.
    """

    if not file_path.exists():
        return None

    content = file_path.read_text(encoding="utf-8")

    # Remove the metadata header.
    parts = content.split("\n\n", 1)

    if len(parts) == 2:
        content = parts[1]

    # Ignore harmless differences in spacing and line breaks.
    return " ".join(content.split())


def record_passage_change(
    airport_name,
    source_url,
    category,
    file_path,
    new_passages
):
    """
    Compare new passages with the previous saved version.
    Record differences for human review only.
    """

    previous_text = read_previous_passages(file_path)

    # No previous file means this is the first baseline.
    if previous_text is None:
        return

    if new_passages:
        new_text = "\n\n--- PASSAGE ---\n\n".join(new_passages)
    else:
        new_text = (
            "No matching passages were found during this check.\n"
            "This does not mean the airport has no relevant rules."
        )

    new_text_normalized = " ".join(new_text.split())

    # No meaningful difference: nothing to review.
    if previous_text == new_text_normalized:
        return

    # Load the existing review queue.
    if REVIEW_FILE.exists():
        try:
            review_data = json.loads(
                REVIEW_FILE.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError):
            review_data = {"reviews": []}
    else:
        review_data = {"reviews": []}

    if not isinstance(review_data.get("reviews"), list):
        review_data = {"reviews": []}

        if not new_passages:
        review_note = (
            "No matching passages were found in this check, although "
            "passages were found previously. The information may have "
            "moved, the page may have changed, or extraction may have "
            "failed. This is not confirmation that an airport rule "
            "has been removed. Check the official source manually."
        )
    else:
        review_note = (
            "A difference was detected in extracted website text. "
            "This is not confirmation that an airport rule changed. "
            "Check the official source manually."
        )

    review_item = {
        "airport": airport_name,
        "source": source_url,
        "category": category,
        "detected_at_utc": now_utc(),
        "status": "needs_review",
        "previous_text": previous_text,
        "new_text": new_text,
        "note": review_note
    }

    review_data["reviews"].append(review_item)

    REVIEW_FILE.write_text(
        json.dumps(review_data, indent=2),
        encoding="utf-8"
    )

    print(
        f"REVIEW NEEDED: {airport_name} - {category}"
    )
def monitor_airport(airport, previous):
    name = airport["airport"]
    url = airport["source"]
    slug = make_slug(name)

    snapshot_file = SNAPSHOT_DIR / f"{slug}.txt"
    liquids_file = EXTRACTED_DIR / f"{slug}_liquids.txt"
    electronics_file = (
        EXTRACTED_DIR / f"{slug}_large_electronics.txt"
    )

    previous_hash = previous.get("content_hash")

    result = {
        "airport": name,
        "url": url,
        "baseline_ml": previous.get("baseline_ml"),
        "checked_at_utc": now_utc(),
        "check_status": "failed",
        "change_detected": False,
        "change_type": "check_failed",
        "content_hash": previous_hash,
        "extraction": {
            "liquids_passages": None,
            "large_electronics_passages": None,
            "liquids_file": str(liquids_file),
            "large_electronics_file": str(electronics_file)
        },
        "error": None
    }

    try:
        response = requests.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": (
                    "text/html,application/xhtml+xml,"
                    "application/xml;q=0.9,*/*;q=0.8"
                ),
                "Accept-Language": "en-GB,en;q=0.9"
            },
            timeout=30
        )

        response.raise_for_status()

        content_type = response.headers.get(
            "Content-Type", ""
        )

        if "html" not in content_type.lower():
            raise ValueError(
                "Website did not return HTML content"
            )

        page_text = clean_page(response.text)

        if len(page_text) < 200:
            raise ValueError(
                "Website returned too little readable page text"
            )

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

        # Save the full readable page.
        snapshot_file.write_text(
            page_text,
            encoding="utf-8"
        )

        # Extract liquids and large-electronics passages.
        liquids_passages = extract_passages(
            page_text,
            LIQUIDS_TERMS
        )

        electronics_passages = extract_passages(
            page_text,
            ELECTRONICS_TERMS
        )
        # Compare new passages with the previous saved versions.
        # Differences are recorded for human review only.
        record_passage_change(
            name,
            url,
            "Liquids and liquids screening",
            liquids_file,
            liquids_passages
        )

        record_passage_change(
            name,
            url,
            "Large electronics and screening",
            electronics_file,
            electronics_passages
        )
        # Save the extracted passages separately.
        save_passages(
            liquids_file,
            name,
            "Liquids and liquids screening",
            liquids_passages
        )

        save_passages(
            electronics_file,
            name,
            "Large electronics and screening",
            electronics_passages
        )

        result.update({
            "check_status": "success",
            "change_detected": change_detected,
            "change_type": change_type,
            "content_hash": content_hash,
            "extraction": {
                "liquids_passages": len(liquids_passages),
                "large_electronics_passages": len(electronics_passages),
                "liquids_file": str(liquids_file),
                "large_electronics_file": str(electronics_file)
            },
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
        # Create an empty review queue if one does not exist.
    if not REVIEW_FILE.exists():
        REVIEW_FILE.write_text(
            json.dumps({"reviews": []}, indent=2),
            encoding="utf-8"
        )
    DATA_DIR.mkdir(exist_ok=True)
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    EXTRACTED_DIR.mkdir(exist_ok=True)

    airports = load_airports()

    # Load previous monitoring results.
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

    for airport in airports:
        name = airport["airport"]

        print(f"Checking {name}...")

        previous = previous_results.get(name, {})

        result = monitor_airport(airport, previous)
        results.append(result)

        print(
            f"{name}: "
            f"{result['check_status']} - "
            f"{result['change_type']}"
        )

        if result["check_status"] == "success":
            extraction = result["extraction"]

            print(
                "Passages found - "
                f"Liquids: {extraction['liquids_passages']}, "
                "Large electronics: "
                f"{extraction['large_electronics_passages']}"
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
