#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Create bill-by-status charts for Housing, Education, and Business.

Withdrawn bills are excluded. All three charts use the same set of observed
non-withdrawn statuses, including zero counts where a category has no bills.
Creates three Datawrapper-ready CSV files and three charts in Datawrapper.
When DATAWRAPPER_ACCESS_TOKEN is not set, the script prompts for the API key.
Add --publish to publish the charts after uploading data; use --data-only to
write the CSV files without contacting Datawrapper.

Examples:
    uv run assignment6.py
    uv run assignment6.py "bill_categories_sample (1).csv"
    uv run assignment6.py --publish
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import sys
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_BASE = "https://api.datawrapper.de/v3"
CATEGORIES = ("Housing", "Education", "Business")
REQUIRED_COLUMNS = ("Status", *CATEGORIES)
STATUS_ORDER = (
    "New",
    "Under Council Review",
    "Enacted",
    "Under Congressional Review",
    "Official Law",
)
BYLINE = "Sela Quiniones"
SOURCE_NAME = "D.C. Council"
OVERLAP_NOTE = "Bill categories can overlap. A bill may be counted in more than one category chart."
CHART_TITLES = {
    "Housing": "Most Washington, D.C., Bills about Housing are under Council Review",
    "Education": "Most Washington, D.C., bills about education are under council review",
    "Business": "Most Washington, D.C., bills about businesses are under council review",
}


def truthy(value: str) -> bool:
    return value.strip().lower() in {"true", "1", "yes", "y"}


def read_counts(csv_path: Path) -> dict[str, Counter[str]]:
    counts = {category: Counter() for category in CATEGORIES}
    all_statuses: set[str] = set()
    with csv_path.open("r", newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames:
            raise ValueError("The input CSV has no header row.")
        missing = [name for name in REQUIRED_COLUMNS if name not in reader.fieldnames]
        if missing:
            raise ValueError("Missing required CSV column(s): " + ", ".join(missing))

        for row in reader:
            status = (row.get("Status") or "").strip()
            if not status:
                status = "Unknown status"
            if "withdraw" in status.casefold():
                continue
            all_statuses.add(status)
            for category in CATEGORIES:
                value = (row.get(category) or "").strip()
                if not value:
                    continue
                if truthy(value):
                    counts[category][status] += 1

    # Include the requested and observed non-withdrawn statuses in every category.
    all_statuses.update(STATUS_ORDER)
    for category in CATEGORIES:
        for status in all_statuses:
            counts[category].setdefault(status, 0)
    return counts


def dataset_csv(counts: Counter[str]) -> str:
    """Return a two-column CSV that Datawrapper can use for a bar chart."""
    from io import StringIO

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("Status", "Number of bills"))
    ordered_statuses = [status for status in STATUS_ORDER if status in counts]
    extra_statuses = sorted(
        (status for status in counts if status not in STATUS_ORDER),
        key=str.casefold,
    )
    for status in (*ordered_statuses, *extra_statuses):
        writer.writerow((status, counts[status]))
    return output.getvalue()


def api_request(token: str, method: str, endpoint: str, body: bytes | None = None,
                content_type: str = "application/json") -> dict | None:
    request = Request(
        API_BASE + endpoint,
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "Accept": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            response_body = response.read()
    except HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Datawrapper API returned HTTP {exc.code}: {details}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not reach Datawrapper API: {exc.reason}") from exc
    if not response_body:
        return None
    return json.loads(response_body.decode("utf-8"))


def create_chart(token: str, category: str, csv_text: str, publish: bool) -> tuple[str, str | None]:
    chart = api_request(
        token,
        "POST",
        "/charts",
        json.dumps({"title": CHART_TITLES[category], "type": "d3-bars"}).encode("utf-8"),
    )
    if not chart or not chart.get("id"):
        raise RuntimeError(f"Datawrapper did not return a chart ID for {category}.")
    chart_id = chart["id"]
    api_request(token, "PUT", f"/charts/{chart_id}/data", csv_text.encode("utf-8"), "text/csv")
    metadata = {
        "describe": {
            "intro": (
                f"Counts bills marked as {category} by legislative status. "
                "Withdrawn bills are excluded."
            ),
            "byline": BYLINE,
            "source-name": SOURCE_NAME,
            "aria-description": (
                f"Bar chart showing the number of {category.lower()} bills "
                "for each legislative status. Withdrawn bills are excluded."
            ),
        },
        "annotate": {"notes": OVERLAP_NOTE},
    }
    api_request(
        token,
        "PATCH",
        f"/charts/{chart_id}",
        json.dumps({"metadata": metadata}).encode("utf-8"),
    )
    if publish:
        api_request(token, "POST", f"/charts/{chart_id}/publish")
    return chart_id, chart.get("publicUrl") or chart.get("url")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_csv", nargs="?", type=Path,
                        default=Path(__file__).resolve().parent / "bill_categories_sample (1).csv",
                        help="Source CSV (defaults to a CSV beside this script)")
    parser.add_argument("--output-dir", type=Path, default=Path("datawrapper_output"),
                        help="Directory for the three chart data CSV files")
    parser.add_argument("--data-only", action="store_true",
                        help="Write the three CSV files without creating Datawrapper charts")
    parser.add_argument("--publish", action="store_true",
                        help="Publish the newly created charts after uploading their data")
    args = parser.parse_args()

    if not args.input_csv.is_file():
        parser.error(f"Input CSV not found: {args.input_csv}")

    token = os.environ.get("DATAWRAPPER_ACCESS_TOKEN")
    if not args.data_only and not token:
        token = getpass.getpass("Enter your Datawrapper API key, then press Return: ").strip()
        if not token:
            parser.error("No API key entered. Run again and paste your Datawrapper API key.")

    try:
        counts_by_category = read_counts(args.input_csv)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for category in CATEGORIES:
            csv_text = dataset_csv(counts_by_category[category])
            output_path = args.output_dir / f"{category.lower()}_bills_by_status.csv"
            output_path.write_text(csv_text, encoding="utf-8")
            print(f"Wrote {output_path}")

            if not args.data_only:
                chart_id, _ = create_chart(token, category, csv_text, args.publish)
                print(f"Created {category} chart (ID {chart_id}). Find it in your Datawrapper Archive.")
                if args.publish:
                    print(f"Published {category} chart: https://www.datawrapper.de/_/{chart_id}/")
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
