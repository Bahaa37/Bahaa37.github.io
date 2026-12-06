"""ATS gate for the generated CV PDF.

An applicant tracking system reads the PDF's text layer, not its appearance. If the
text does not come out clean and in reading order, the CV is filtered out before a
human ever sees it. This script is the acceptance criterion for the print renderer.

Usage:  python _tools/ats_check.py [path-to-pdf]
"""

import sys
from pathlib import Path

from pypdf import PdfReader

DEFAULT_PDF = Path(__file__).resolve().parent.parent / "publish" / "wwwroot" / "Bahaa-Aldeen-Mohamed-CV.pdf"

# Section headings that must survive extraction, in the order the document prints them.
REQUIRED_HEADINGS = [
    "PROFESSIONAL SUMMARY",
    "TECHNICAL SKILLS",
    "PROFESSIONAL EXPERIENCE",
    "SIDE PROJECTS",
    "AWARDS AND RECOGNITION",
    "EDUCATION",
    "CERTIFICATIONS",
]

# Facts a recruiter or parser must be able to read.
REQUIRED_FACTS = [
    "Bahaa Aldeen Mohamed",
    "Andalusia Business Solutions",
    "PS Digital",
    "MEEM Development",
    "Bahaa.dev.net@gmail.com",
    "+20 105 555 3796",
    "github.com/Bahaa37",
    "linkedin.com/in/bahaamohamed-dev",
    # The portfolio URL is the CV's only route to the case studies and diagrams. If it
    # does not extract, it is as broken as an unreadable phone number.
    "bahaa37.github.io",
    # The flagship metric. Lives in the Andalusia bullet prose (the number was moved
    # out of the separate metric field so a scanner hits it inside the sentence).
    "5-7 working days to a maximum of 3",
    "9 countries",
    # From here down: the CV source's own text, one line per bullet, in the order the
    # PDF prints it. Each is the figure the bullet carries or the way the bullet opens,
    # as the PDF prints it, so a bullet that drops out of the print fails the build.
    # The PDF once carried only part of the source's bullets and no side projects at
    # all. "Healthcare" is pinned from the summary, the only place the source has it.
    # The two Andalusia bullets the site has and the source lacks carry no pin.
    # Summary, then Andalusia Business Solutions:
    "backend systems for healthcare and payments",
    "supply chain module",
    "Hospital management information system used in Egypt and Saudi Arabia",
    "51 audited regression cycles",
    "Wrote the project template and rules",
    "more than 24 workflows",
    "Documented the orchestrator API with OpenAPI",
    "70 EF6 migrations",
    "Shipped the clinical drug form features on the release line",
    "Converted 802 methods to async",
    "verified 179 endpoints",
    "1,200 requests at 535 requests per second",
    "about 7,300 goods receipts",
    "RabbitMQ message-flow monitor in two days",
    "drug track-and-trace integration",
    "database change requests",
    "autonomous AI agent on Microsoft Copilot Studio",
    "AI workshop for 23 HR staff from 8 teams",
    "Top contributor among 29 to the engineering wiki: 175 pages",
    # PS Digital, 2024 to 2025:
    "an 18-month, single-owner migration",
    "the Thawani gateway",
    "15 findings",
    "role for 45 days during an unplanned absence",
    "Upgraded enterprise projects to current C#",
    "Integrated payment providers, email and SMS gateways",
    # MEEM Development:
    "covering five cities, and set up the project structure for a team of 5",
    "Helped select a modular monolith over microservices",
    "Produced the architecture and workflow diagrams the team built from",
    # PS Digital, 2023 to 2024:
    "Promoted twice in the first year",
    "from Web Forms to MVC",
    "Replaced Entity Framework with Dapper on the slowest paths",
    "Supported the move to Azure, shifting data processing and storage",
    # Side projects and awards:
    "Multi-tenant SaaS for real-estate brokerages",
    "Windoor Wizard Builder. SaaS for UPVC window and door workshops",
    "Award for engineering time and cost savings",
    "Subject Matter Expert recognition",
]

# Two pages is the target. Until the owner settles whether the CV may run to three, a
# longer document warns and does not fail: with every bullet of the CV source the print
# is three pages at a readable size (PrintCv.razor.css), and dropping bullets to reach
# two is his decision, not the build's.
MAX_PAGES = 2


def main() -> int:
    pdf_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PDF

    if not pdf_path.exists():
        print(f"FAIL  PDF not found: {pdf_path}")
        return 1

    reader = PdfReader(str(pdf_path))
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages)
    # Normalise the dashes and non-breaking spaces a PDF renderer introduces.
    flat = " ".join(text.replace("–", "-").replace("—", "-").replace("\xa0", " ").split())

    failures: list[str] = []
    warnings: list[str] = []

    print(f"PDF:   {pdf_path.name}")
    print(f"Pages: {len(reader.pages)}")
    print(f"Chars extracted: {len(text):,}")
    print()

    if len(text.strip()) < 1500:
        failures.append(
            f"Only {len(text.strip())} characters extracted — the text layer is missing or the "
            "content was rendered as graphics."
        )

    if len(reader.pages) > MAX_PAGES:
        warnings.append(f"{len(reader.pages)} pages; the target is {MAX_PAGES}.")

    print("Section headings")
    for heading in REQUIRED_HEADINGS:
        ok = heading.lower() in flat.lower()
        print(f"  {'OK  ' if ok else 'MISS'}  {heading}")
        if not ok:
            failures.append(f"Heading not extractable: {heading}")

    print()
    print("Required facts")
    for fact in REQUIRED_FACTS:
        needle = " ".join(fact.replace("–", "-").split()).lower()
        ok = needle in flat.lower()
        print(f"  {'OK  ' if ok else 'MISS'}  {fact}")
        if not ok:
            failures.append(f"Fact not extractable: {fact}")

    print()
    print("Reading order")
    # Headings must appear in the same order the document presents them. Multi-column or
    # float-based layouts scramble this, which is the classic way a CV parses wrongly.
    positions = [(h, flat.lower().find(h.lower())) for h in REQUIRED_HEADINGS]
    found = [(h, i) for h, i in positions if i >= 0]
    ordered = all(found[i][1] < found[i + 1][1] for i in range(len(found) - 1))
    print(f"  {'OK  ' if ordered else 'FAIL'}  headings appear in document order")
    if not ordered:
        failures.append("Headings extract out of order — layout is not linear.")

    print()
    if warnings:
        for warning in warnings:
            print(f"WARN  {warning}")
        print()

    if failures:
        print(f"RESULT: FAIL ({len(failures)} issue{'s' if len(failures) != 1 else ''})")
        for failure in failures:
            print(f"  - {failure}")
        return 1

    print("RESULT: PASS — the PDF is machine-readable and in reading order.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
