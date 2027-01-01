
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
FINDINGS_FILE = DATA_DIR / "automated_findings.json"


# These terms identify relevant website sentences.
# They do not prove that an airport rule has changed.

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


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def make_slug(name):
    """Create a safe filename from an airport name."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def load_airports():
    """Load airport names and source URLs."""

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
    """Remove page elements that are not useful for text monitoring."""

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
    Extract sentences containing relevant security terms.

    This creates focused evidence for human review.
    It does not determine or verify airport rules.
    """

    sentences = re.split(r"(?<=[.!?])\s+|(?<=\s-\s)", page_text)

    passages = []
    seen = set()

    for sentence in sentences:
        sentence = " ".join(sentence.split())

        if not sentence:
            continue

        sentence_lower = sentence.lower()

        if any(term.lower() in sentence_lower for term in terms):

            comparison_text = sentence_lower.strip()

            if comparison_text not in seen:
                passages.append(sentence)
                seen.add(comparison_text)

    return passages


def save_passages(file_path, airport_name, category, passages):
    """Save extracted sentences for later comparison."""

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
    """Read previously saved passages without their changing metadata."""

    if not file_path.exists():
        return None

    content = file_path.read_text(encoding="utf-8")

    parts = content.split("\n\n", 1)

    if len(parts) == 2:
        content = parts[1]

    return " ".join(content.split())


def save_automated_findings(airport_name, findings):
    """
    Save automatically extracted evidence separately.
    This never changes manually verified airport rules.
    """

    if FINDINGS_FILE.exists():
        try:
            with open(FINDINGS_FILE, "r", encoding="utf-8") as file:
                all_findings = json.load(file)
        except (json.JSONDecodeError, OSError):
            all_findings = {"airports": {}}
    else:
        all_findings = {"airports": {}}

    all_findings.setdefault("airports", {})

    all_findings["airports"][airport_name] = {
        "collected_at_utc": now_utc(),
        "findings": findings
    }

    with open(FINDINGS_FILE, "w", encoding="utf-8") as file:
        json.dump(all_findings, file, indent=2, ensure_ascii=False)


def record_passage_change(
    airport_name,
    source_url,
    category,
    file_path,
    new_passages
):
    """
    Compare new extracted sentences with the previous baseline.
    Record differences for human review only.
    """

    previous_text = read_previous_passages(file_path)

    # First run using this extraction method creates a baseline.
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

    if previous_text == new_text_normalized:
        return

    # Preserve existing queue records.
    if REVIEW_FILE.exists():
        try:
            review_data = json.loads(
                REVIEW_FILE.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError) as error:
            raise ValueError(
                "The review queue could not be read safely. "
                "No review records have been overwritten."
            ) from error
    else:
        review_data = {"reviews": []}

    if not isinstance(review_data, dict):
        raise ValueError("The review queue has an invalid structure.")

    if not isinstance(review_data.get("reviews"), list):
        raise ValueError("The review queue is missing its reviews list.")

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
            "A difference was detected in extracted website sentences. "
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

    print(f"REVIEW NEEDED: {airport_name} - {category}")


def record_electronics_conflict(airport_name, source_url, passages):
    """
    Flag pages that contain both:
    - guidance saying large electronics can stay in hand luggage
    - guidance saying laptops or tablets may need separate screening

    This is a prompt for human review, not a decision about the rule.
    """

    combined_text = "\n".join(passages)
    text_lower = combined_text.lower()

    stay_pattern = (
        r"(?:can|may)\s+(?:also\s+)?be\s+left\s+"
        r"(?:inside|in)\s+your\s+hand luggage"
    )

    remove_pattern = r"may be asked to remove"

    has_stay_guidance = (
        re.search(stay_pattern, text_lower) is not None
    )

    has_removal_guidance = (
        re.search(remove_pattern, text_lower) is not None
        and (
            "laptop" in text_lower
            or "tablet" in text_lower
        )
    )

    # Only continue if both types of guidance appear.
    if not (has_stay_guidance and has_removal_guidance):
        return

    category = "Potentially conflicting electronics guidance"

    # Read the existing review queue safely.
    if REVIEW_FILE.exists():
        try:
            review_data = json.loads(
                REVIEW_FILE.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError) as error:
            raise ValueError(
                "The review queue could not be read safely. "
                "No review records have been overwritten."
            ) from error
    else:
        review_data = {"reviews": []}

    if not isinstance(review_data, dict):
        raise ValueError("The review queue has an invalid structure.")

    if not isinstance(review_data.get("reviews"), list):
        raise ValueError("The review queue is missing its reviews list.")

    # Do not add another alert if this issue is already recorded.
    already_recorded = any(
        item.get("airport") == airport_name
        and item.get("category") == category
        for item in review_data["reviews"]
        if isinstance(item, dict)
    )

    if already_recorded:
        return

    review_item = {
        "airport": airport_name,
        "source": source_url,
        "category": category,
        "detected_at_utc": now_utc(),
        "status": "needs_review",
        "previous_text": "",
        "new_text": combined_text,
        "note": (
            "The official page contains both guidance saying large "
            "electronics can stay in hand luggage and guidance saying "
            "laptops or tablets may be removed for separate screening. "
            "These statements may relate to different circumstances or "
            "screening procedures. This is not confirmation of a rule "
            "change or proof that the guidance conflicts. A person must "
            "check the official source and clarify the applicable rule."
        )
    }

    review_data["reviews"].append(review_item)

    REVIEW_FILE.write_text(
        json.dumps(review_data, indent=2),
        encoding="utf-8"
    )

    print(
        f"CONFLICTING GUIDANCE FOR REVIEW: {airport_name}"
    )


def extract_automated_findings(page_text):
    """
    Collect relevant airport security rule evidence.
    This extracts candidate evidence only. It does not verify or approve rules.
    """

    sentences = re.split(r"(?<=[.!?])\s+", page_text)

    findings = {
        "liquids_allowance": [],
        "liquids_screening": [],
        "container_restrictions": [],
        "large_electronics": [],
        "terminal_applicability": []
    }

    allowance_terms = [
        "100ml", "100 ml", "100 millilitre",
        "100 milliliter", "2 litre", "2 liter",
        "two litres", "two liters", "2000ml",
        "2000 ml", "2000ml", "two litres"
    ]

    screening_terms = [
        "remain in your hand luggage",
        "stay inside your hand luggage",
        "remain inside your cabin bag",
        "stay inside your cabin bag",
        "can be left in your hand luggage",
        "can stay inside your cabin bag",
        "must be removed from your bag",
        "remove liquids from your bag"
    ]

    container_terms = [
        "metal bottle", "metal container",
        "insulated bottle", "insulated container",
        "double-walled", "double walled",
        "reusable metal bottle"
    ]

    electronics_terms = [
    "electrical items can be left in your hand luggage",
    "electronics can be left in your hand luggage",
    "laptops can be left in your hand luggage",
    "laptops must be removed from your bag",
    "laptops must be taken out of your bag",
    "remove your laptop from your bag",
    "remove laptops from your bag",
    "electronic devices must be removed from your bag",
    "electrical items must be removed from your bag"
]

    for sentence in sentences:
        sentence = " ".join(sentence.split())

        if not sentence or len(sentence) > 700:
            continue

        lower = sentence.lower()

        # Ordinary liquids allowance evidence.
        if any(term in lower for term in allowance_terms):
            if any(word in lower for word in [
                "liquid", "container", "bottle", "security"
            ]):
                findings["liquids_allowance"].append(sentence)

        # Liquids screening evidence.
        if any(term in lower for term in screening_terms):
            findings["liquids_screening"].append(sentence)

        # Special container restrictions.
        if any(term in lower for term in container_terms):
            findings["container_restrictions"].append(sentence)

        # Large electronics evidence.
        if any(term in lower for term in electronics_terms):
            findings["large_electronics"].append(sentence)

        # Only retain terminal references that also mention a rule.
        if "terminal" in lower and any(word in lower for word in [
            "liquid", "security", "screening", "electronic",
            "laptop", "rule", "applies"
        ]):
            findings["terminal_applicability"].append(sentence)

    # Remove duplicate sentences while preserving their order.
    for category in findings:
        findings[category] = list(dict.fromkeys(
            findings[category]
        ))

    return findings

def extract_clean_electronics_rules(findings):
    """
    Extract exact electronics rule statements from the evidence.
    These are proposals only, not verified airport rules.
    """

    clean_rules = []

    for passage in findings.get("large_electronics", []):
        match = re.search(
            r"Electrical items can be left in your hand luggage for the security search",
            passage,
            re.IGNORECASE
        )

        if match:
            rule = match.group(0)

            if rule not in clean_rules:
                clean_rules.append(rule)

    return clean_rules

def monitor_airport(airport, previous):
    name = airport["airport"]
    url = airport["source"]
    slug = make_slug(name)

    snapshot_file = SNAPSHOT_DIR / f"{slug}.txt"

    # New filenames preserve the original extraction files.
    liquids_file = (
        EXTRACTED_DIR / f"{slug}_liquids_rules_v2.txt"
    )

    electronics_file = (
        EXTRACTED_DIR / f"{slug}_large_electronics_rules_v2.txt"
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

        snapshot_file.write_text(
            page_text,
            encoding="utf-8"
        )

        liquids_passages = extract_passages(
            page_text,
            LIQUIDS_TERMS
        )

        electronics_passages = extract_passages(
            page_text,
            ELECTRONICS_TERMS
        )
        
        automated_findings = extract_automated_findings(page_text)

        automated_findings["clean_proposed_rules"] = {
            "large_electronics": extract_clean_electronics_rules(
                automated_findings
            )
        }

        save_automated_findings(airport["airport"], automated_findings)

        # Compare against the new extraction baselines.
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

        # Check for potentially conflicting electronics guidance.
        record_electronics_conflict(
            name,
            url,
            electronics_passages
        )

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
    DATA_DIR.mkdir(exist_ok=True)
    SNAPSHOT_DIR.mkdir(exist_ok=True)
    EXTRACTED_DIR.mkdir(exist_ok=True)

    # Create an empty review queue only if one does not exist.
    if not REVIEW_FILE.exists():
        REVIEW_FILE.write_text(
            json.dumps({"reviews": []}, indent=2),
            encoding="utf-8"
        )

    airports = load_airports()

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
