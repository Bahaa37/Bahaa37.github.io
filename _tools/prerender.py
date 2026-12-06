"""Write a real, crawlable HTML page for every route.

The app is client-rendered WebAssembly, so `view-source` on the published site shows an
empty shell. Google can execute JavaScript, but WASM is heavier and not guaranteed, and
the crawlers behind AI answer engines largely do not execute it at all —
which is precisely the audience a CV needs to reach in 2026.

Worse, the previous approach copied `index.html` verbatim to each route, so `/cv` and
`/work/windoor-wizard-builder` served the *same* title, the same description and an
`og:url` pointing at `/`. To a crawler the site was three copies of one page.

This script replaces that copy step. For each route it writes an `index.html` carrying:

  * a title and description written for that route,
  * matching Open Graph tags with the route's own canonical URL,
  * JSON-LD describing what the route actually is, and
  * the route's real text content inside `<div id="app">`.

That last point is the one that matters most. Blazor replaces the contents of `#app`
when it boots, so markup placed there is what a non-executing crawler reads and what a
person sees before the runtime arrives — and it costs the app nothing.

Everything is derived from cv.json, so the prerendered text cannot drift from the CV.

Usage:  python _tools/prerender.py <publish-dir> [--base-url https://example.com]
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASE_URL = "https://bahaa37.github.io"


def route_address(base_url: str, path: str) -> str:
    """A route's address, with the trailing slash every route except the root ends in.

    GitHub Pages answers the slash-less form ("https://bahaa37.github.io/cv") with a 301
    to the slashed one, so only the slashed form is an address a page is served at. The
    canonical, og:url, sitemap.xml, llms.txt and the JSON-LD breadcrumbs all take theirs
    from here.
    """
    return f"{base_url}/{path}/" if path else f"{base_url}/"


@dataclass
class Route:
    """One crawlable URL and everything that distinguishes it from the others."""

    path: str  # "" for the site root, otherwise "cv", "work/slug", ...
    title: str
    description: str
    body: str = ""
    json_ld: list[dict] = field(default_factory=list)
    # Full-bleed markup injected ahead of the measured .prerendered document —
    # the home route's hero and marquee, which must escape the 46rem column. The
    # home route also puts one .prerendered block of its own in here where the
    # page's order needs a measured block before the body (home_pre_body).
    pre_body: str = ""
    # Excluded from sitemap.xml and marked noindex. Used for 404.
    indexable: bool = True
    # The page's Open Graph type: the home page's "profile", a case study's "article",
    # and otherwise "website".
    og_type: str = "website"
    # Whether the page renders with MainLayout.razor's chrome. False for the printable
    # CV, whose page uses EmptyLayout: its saved copy carries no site header, contact
    # dock or footer either, so the boot swap takes none of them away.
    site_chrome: bool = True

    @property
    def url(self) -> str:
        # Still a template: render(), the sitemap and llms.txt fill in {base}.
        return route_address("{base}", self.path)


# --------------------------------------------------------------------------------------
# Content helpers
# --------------------------------------------------------------------------------------


def e(value: str) -> str:
    return html.escape(value or "", quote=True)


def month_name(year_month: str | None) -> str:
    """'2024-11' -> 'November 2024'. None means the role is current."""
    if not year_month:
        return "Present"
    names = [
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ]
    year, month = year_month.split("-")
    return f"{names[int(month) - 1]} {year}"


def period_text(period: dict) -> str:
    return f"{month_name(period.get('start'))} – {month_name(period.get('end'))}"


# --------------------------------------------------------------------------------------
# Per-route bodies
# --------------------------------------------------------------------------------------


# The static markup mirror of TestimonialCard.razor. Like the shell header, this is a
# deliberate duplication: the same quote renders here (pre-boot, crawler-visible) and
# from Blazor after boot, so a markup change must land in both places. The class names
# are styled by app.css, which both copies share.
#
# The identity rule lives with the data: every entry carries a LinkedIn or GitHub URL,
# and the source link points at whichever exists — LinkedIn first, labelled by its own
# host so it can never claim more than the URL does.
def _testimonial_meta(testimonial: dict) -> str | None:
    parts = [
        testimonial[key]
        for key in ("role", "company")
        if testimonial.get(key)
    ]
    return ", ".join(parts) or None


def _testimonial_link(testimonial: dict) -> str | None:
    return testimonial.get("linkedIn") or testimonial.get("gitHub")


def _host(link: str) -> str:
    """The link's own host, minus www — the label claims exactly what the URL is."""
    host = urlparse(link).netloc or link
    return host[4:] if host.startswith("www.") else host


def testimonial_figure(testimonial: dict) -> str:
    name = testimonial["name"]
    link = _testimonial_link(testimonial)
    meta = _testimonial_meta(testimonial)
    source = (
        f'<a class="testimonial__source" href="{e(link)}" rel="noopener noreferrer">'
        f"{e(_host(link))}</a>"
        if link else ""
    )
    by_meta = f'<span class="testimonial__meta">{e(meta)}</span>' if meta else ""

    return (
        '<figure class="hl-card testimonial">'
        '<blockquote class="testimonial__quote">'
        f'<p class="hl-lead">{e(testimonial["text"])}</p>'
        "</blockquote>"
        '<figcaption class="testimonial__by">'
        f'<span class="testimonial__name">{e(name)}</span>'
        f"{by_meta}"
        f"{source}"
        "</figcaption>"
        "</figure>"
    )


def testimonials_body(testimonials: list[dict], cv: dict) -> str:
    if not testimonials:
        email = cv["profile"]["email"]
        # The empty state mirrors TestimonialsPage.razor: the invitation, plus
        # the data file as a console — one line, an empty array. Change both.
        return f"""
      <section class="sheet"><div class="shell">
      <nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a>
        <span aria-hidden="true">/</span><a href="/testimonials">Testimonials</a></nav>
      <h1 class="sheet__title">No recommendations yet</h1>
      <p class="sheet__lede">If we have worked together and you would like to add one,
         <a href="mailto:{e(email)}">get in touch</a> - yours will be the first.</p>
      <div class="hl-window testimonials__empty">
      <div class="hl-window__bar">
      <div class="hl-window__dots"><i></i><i></i><i></i></div>
      <span class="hl-window__title">testimonials.json</span></div>
      <div class="hl-window__log testimonials__empty-log">
      <p class="hl-window__line hl-window__line--cmd">testimonials.json → []</p>
      </div></div>
      </div></section>
    """

    figures = "".join(testimonial_figure(t) for t in testimonials)
    return f"""
      <article class="testimonials"><div class="shell">
      <nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a>
        <span aria-hidden="true">/</span><a href="/testimonials">Testimonials</a></nav>
      <header class="testimonials__head">
      <h1 class="hl-h2 testimonials__title"><span class="hl-dim">What people</span> say</h1>
      <p class="hl-lead testimonials__lede">Recommendations from colleagues and collaborators,
         each one attributed to the person who actually wrote it.</p>
      </header>
      <div class="testimonials__grid">{figures}</div>
      </div></article>
    """


# The static mirror of Hero.razor's console and figures. Like the shell header,
# this is deliberate duplication: the same content renders here (pre-boot,
# crawler-visible, no-JS) and from Blazor after boot, so a markup change must land
# in both places. The four console lines and the two derived figures follow the
# same derivation Hero.razor carries (its anchor phrases are pinned by
# RealCvDocumentTests), read from the same cv.json.


def _ordered_studies(cv: dict) -> list[dict]:
    return sorted(cv.get("caseStudies", []), key=lambda s: s.get("displayOrder", 0))


def _study_url(study: dict) -> str:
    return study.get("writeupUrl") or f"/work/{study['slug']}"


def _organisation(study: dict) -> str:
    """CaseStudy.Organisation ?? "Personal project": only a missing value is replaced."""
    organisation = study.get("organisation")
    return "Personal project" if organisation is None else organisation


def _first_sentence(summary: str) -> str:
    """The situation in one line: everything up to the first period, kept."""
    cut = summary.find(". ")
    return summary[: cut + 1] if cut >= 0 else summary


def _first_containing(values: list[str], needle: str) -> str:
    return next((value for value in values if needle.lower() in value.lower()), "")


def _number_after(text: str, anchor: str) -> int:
    match = re.search(re.escape(anchor) + r"\s*(\d+)", text, re.IGNORECASE)
    return int(match.group(1)) if match else 0


def _number_before(text: str, anchor: str) -> int:
    match = re.search(r"(\d+)\s*" + re.escape(anchor), text, re.IGNORECASE)
    return int(match.group(1)) if match else 0


def _console_run_lines(study: dict) -> str:
    """One console run: command, situation, stack trail, outcome plus the link.

    The static mirror of CaseStudyConsole.RunLines (src/Cv.Web/Components/Showcase/
    CaseStudyConsole.cs). Change both together.
    """
    info = " → ".join(e(tech) for tech in (study.get("stack") or [])[:4])
    outcome = e((study.get("outcomes") or [""])[0])
    return (
        f'<p class="hl-window__line hl-window__line--cmd">open {e(study["slug"])}</p>\n'
        f'<p class="hl-window__line hl-window__line--muted">{e(_first_sentence(study.get("summary", "")))}</p>\n'
        f'<p class="hl-window__line hl-window__line--info">{info}</p>\n'
        f'<p class="hl-window__result">◆ {outcome} '
        f'<a href="{e(_study_url(study))}">Read the case study →</a></p>'
    )


def _hero_figures(cv: dict) -> list[tuple[str, int]]:
    studies = _ordered_studies(cv)
    summaries = [s.get("summary", "") for s in studies]
    outcomes = [o for s in studies for o in s.get("outcomes", [])]

    markets = _number_after(_first_containing(summaries, "9 countries"), "across")
    gateways = _number_before(_first_containing(outcomes, "payment gateways"), "payment gateways")
    upgrade_days = _number_after(_first_containing(outcomes, "5-7 working days"), "maximum of")
    decision_records = _number_before(
        _first_containing(outcomes, "architecture decision records"),
        "architecture decision records",
    )
    awards = len(cv.get("awards", []))

    return [
        (f"countries on one payment API, {gateways} gateways behind it", markets),
        ("working days per upgrade cycle at most, down from 5-7", upgrade_days),
        ("architecture decision records behind my multi-tenant SaaS", decision_records),
        ("company awards, for that workflow and for AI training", awards),
    ]


def _figure_cell(label: str, value: int) -> str:
    return (
        '<div class="hl-cell hero__fact">'
        f'<dt class="hero__fact-label">{e(label)}</dt>'
        f'<dd class="hero__fact-value"><span data-count-to="{value}" aria-hidden="true">{value}</span>'
        f'<span class="visually-hidden">{value}</span></dd>'
        "</div>"
    )


def _hero_console(studies: list[dict]) -> str:
    if not studies:
        return ""

    # Chip labels are the studies' short titles, as in Hero.razor. data-hl-run stays the
    # slug, the command the console's own "open {slug}" line runs. The title rides in the
    # attributes too.
    # A button, as in Hero.razor: the chip runs a study and navigates nowhere, and the
    # kit writes aria-pressed on the active one, which a link may not carry. So a chip
    # is no longer a way into a study; on the saved page those are the log's own
    # result link and the Selected work index, which links every study.
    chips = "".join(
        f'<button class="hl-chip" type="button" data-hl-run="{e(s["slug"])}"'
        f' title="{e(s.get("shortTitle") or s["title"])}" aria-label="Preview: {e(s.get("shortTitle") or s["title"])}">'
        f'<span class="hl-chip__label">{e(s.get("shortTitle") or s["title"])}</span></button>'
        for s in studies
    )
    templates = "".join(
        f'<template data-hl-run-id="{e(s["slug"])}">{_console_run_lines(s)}</template>'
        for s in studies
    )
    # The static log ships the first study's run COMPLETED, so the no-JS page shows
    # a finished run; hairline.js (when it runs) marks chip #1 and takes over.
    return (
        '<div class="hl-window hl-enter hl-enter--scene hero__console" '
        'style="--hl-enter-delay:350ms" data-hl-console data-hl-interval="6000">'
        '<div class="hl-window__bar">'
        '<div class="hl-window__dots"><i></i><i></i><i></i></div>'
        '<span class="hl-window__title">bahaa · case studies</span></div>'
        f'<div class="hl-window__log" aria-live="off">{_console_run_lines(studies[0])}</div>'
        '<div class="hl-window__status">'
        '<span class="hl-dot" aria-hidden="true"></span><span>Choose a study to preview it</span></div>'
        f'<div class="hl-window__chips">{chips}</div>'
        f"{templates}</div>"
    )


def _tech_marquee(studies: list[dict]) -> str:
    union: list[str] = []
    for study in studies:
        for tech in study.get("stack") or []:
            if tech not in union:
                union.append(tech)

    items = "".join(f'<li class="tech-marquee__item">{e(tech)}</li>' for tech in union)
    # role="region" is what makes aria-label allowed here: a plain div cannot be named.
    # Home.razor renders the same element; change both.
    return (
        '<div class="hl-marquee tech-marquee" data-hl-marquee data-hl-speed="40" role="region" '
        'aria-label="What the case studies used">'
        f'<ul class="hl-marquee__track">{items}</ul></div>'
    )


# --------------------------------------------------------------------------------------
# The skills tabs, mirrored
# --------------------------------------------------------------------------------------
# The static markup mirror of SkillMatrix.razor: the kit's autoplaying tabs, built from
# the same evidence SkillEvidence.cs computes for the booted page. The matcher below is
# a line-for-line port of that C# (word-boundary text match, the rejected-alternative
# rule, tag containment, the alias table, and ForRole for the timeline's stack lines) —
# CHANGE BOTH. A drift shows different evidence in the static copy than after boot,
# which is exactly the kind of silent divergence this file exists to prevent.
#
# Why the tabs are mirrored at all: the kit's engine (hairline.js) runs without Blazor,
# so a data-saver or 2G visitor who never downloads the runtime still gets the whole
# section, tab strip included. Without script, every panel renders stacked and the
# whole matrix reads top to bottom.
#
# The tabs never change on their own, here as in SkillMatrix.razor and StyleGuide.razor.
# The kit always starts a cycle, and a missing or zero interval falls back to 7 s, so
# data-hl-autoplay is one day (86,400,000 ms): no visit sees an automatic change. With
# nothing to pause, the kit's ring button is not mirrored either; the count stays.

# SkillEvidence.cs's Aliases, entry for entry. An alias is an exact synonym of its skill
# ("EF Core" for "Entity Framework Core"), so the record's own wording cites the skill it
# names; it may never widen a match the record does not support. "Entity Framework" was
# one for "Entity Framework Core" and was removed for that reason: the record says Entity
# Framework about the role where Dapper replaced it.
_SKILL_ALIASES: dict[str, list[str]] = {
    "ASP.NET MVC": ["MVC"],
    "Entity Framework Core": ["EF Core"],
    "AI-guided development workflows": ["AI skills"],
    "Autonomous agent development": ["autonomous"],
    "Project templating & rule authoring": ["project template"],
    "Workflow Orchestration (Temporal.io)": ["Temporal"],
    "Solution architecture documents": ["solution architecture documentation"],
    "Microsoft Copilot Studio": ["Copilot Studio"],
    "Microsoft Azure": ["Azure"],
    "Mermaid diagramming": ["Mermaid"],
    "Payment gateway integration": ["payment"],
    "AI training & curriculum design": ["AI training"],
    "API documentation": ["API endpoints"],
    ".NET 9 / .NET 10": [".NET 10", ".NET 9"],
    "Microsoft SQL Server": ["SQL Server"],
}

_LEAD_CATEGORIES = ["Architecture & Patterns", "Cloud, Delivery & AI Engineering"]

# SkillEvidence.cs's RejectionMarkers, ClauseBreaks, Prepositions and NumberWords.
_REJECTION_MARKERS = ("rather than", "instead of", "over")
_CLAUSE_BREAKS = ",;.:"
_PREPOSITIONS = frozenset(("of", "on", "in", "for", "with", "at", "by", "to", "from"))
_NUMBER_WORDS = frozenset(
    "one two three four five six seven eight nine ten eleven twelve dozen hundred "
    "thousand million billion".split()
)


def _last_whole_phrase(text: str, phrase: str) -> int:
    """Where `phrase` last stands as whole words in `text`; -1 when it never does."""
    at = text.find(phrase)
    last = -1
    while at >= 0:
        end = at + len(phrase)
        if (at == 0 or not text[at - 1].isalnum()) and (end == len(text) or not text[end].isalnum()):
            last = at
        at = text.find(phrase, at + 1)
    return last


def _keeps_the_match(word: str) -> bool:
    """A word that shows the marker is not setting the skill aside.

    "over three years on microservices" is a use: "three" is a number and "on" binds the
    skill to the duration. Either one keeps the match.
    """
    bare = "".join(c for c in word if c.isalpha()).lower()
    return any(c.isdigit() for c in word) or bare in _NUMBER_WORDS or bare in _PREPOSITIONS


def _rejected_alternative(text: str, index: int) -> bool:
    """True when the match at `index` is named as the thing not chosen.

    "over", "instead of" or "rather than" stands before it in the same clause (no comma,
    semicolon, colon or full stop between), with at most three words in between, none of
    them a preposition, a number or a digit. That covers "a modular monolith over
    microservices" and "over a microservices design", and leaves "over three years on
    microservices" a use. A tag still counts: it is an explicit claim, not prose.
    """
    clause_start = max(text.rfind(mark, 0, index) for mark in _CLAUSE_BREAKS) + 1
    clause = text[clause_start:index]

    marker_end = -1
    for marker in _REJECTION_MARKERS:
        at = _last_whole_phrase(clause, marker)
        if at >= 0:
            marker_end = max(marker_end, at + len(marker))

    if marker_end < 0:
        return False

    between = clause[marker_end:].split()
    return len(between) <= 3 and not any(_keeps_the_match(word) for word in between)


def _contains_word(text: str, term: str) -> bool:
    """Substring match with letter/digit guards, so 'Git' never hits 'digital'.

    A hit that is a rejected alternative is skipped and the next one is looked for.
    """
    low, tlow = text.lower(), term.lower()
    idx = low.find(tlow)
    while idx >= 0:
        before_ok = idx == 0 or not low[idx - 1].isalnum()
        after = idx + len(tlow)
        after_ok = after >= len(low) or not low[after].isalnum()
        if before_ok and after_ok and not _rejected_alternative(low, idx):
            return True
        idx = low.find(tlow, idx + 1)
    return False


def _mentions(highlight: dict, skill: str) -> bool:
    text = highlight.get("text") or ""
    tags = highlight.get("tags") or []
    if _contains_word(text, skill):
        return True
    if any(skill.lower() in (tag or "").lower() for tag in tags):
        return True
    for alias in _SKILL_ALIASES.get(skill, []):
        if _contains_word(text, alias):
            return True
        if any(alias.lower() in (tag or "").lower() for tag in tags):
            return True
    return False


def _employers_using(skill: str, experience: list[dict]) -> list[str]:
    """Distinct employers whose record mentions the skill, in experience order."""
    seen: list[str] = []
    for entry in experience:
        if any(_mentions(h, skill) for h in entry.get("highlights", [])):
            if entry["company"].lower() not in [c.lower() for c in seen]:
                seen.append(entry["company"])
    return seen


# CareerTimeline.razor's StackLineLimit: six names is where a skimmable line stops being one.
STACK_LINE_LIMIT = 6


def _role_stack(entry: dict, groups: list[dict]) -> list[str]:
    """The vocabulary names one role's own record mentions, in first-mention order.

    SkillEvidence.ForRole (SkillEvidence.cs), step for step — CHANGE BOTH. Pass one
    takes what the record is explicit about: the skill named in the bullet text, or a
    tag that is exactly the skill. Pass two takes the looser matches _mentions accepts
    (a tag that contains the skill or one of its aliases), and only after them, so a
    byline leads with what the record names outright and not with what a generic
    "Architecture" tag implies. Last, a longer name goes once a shorter one in the line
    is contained in it: "Workflow Orchestration (Temporal.io)" beside "Temporal" reads
    as duplication.

    >>> groups = [{"category": "Architecture", "skills": ["Microservices"]}]
    >>> _role_stack({"highlights": [{"text": "Helped choose a modular monolith over microservices.",
    ...                              "tags": ["Modular Monolith"]}]}, groups)
    []
    >>> _role_stack({"highlights": [{"text": "Helped choose a modular monolith over microservices.",
    ...                              "tags": ["Microservices"]}]}, groups)
    ['Microservices']
    >>> groups = [{"category": "AI", "skills": ["Microsoft Copilot Studio"]}]
    >>> _role_stack({"highlights": [{"text": "Built an agent.", "tags": ["Copilot Studio"]}]}, groups)
    ['Microsoft Copilot Studio']
    >>> groups = [{"category": "Data", "skills": ["Temporal", "Workflow Orchestration (Temporal.io)"]}]
    >>> _role_stack({"highlights": [{"text": "Led the re-architecture of the platform's Temporal.io orchestrator."}]},
    ...             groups)
    ['Temporal']
    """
    taken: set[str] = set()
    specific: list[str] = []
    loose: list[str] = []

    for highlight in entry.get("highlights", []):
        text = highlight.get("text") or ""
        tags = [(tag or "").lower() for tag in highlight.get("tags") or []]
        for group in groups:
            for skill in group.get("skills", []):
                if skill.lower() not in taken and (
                    _contains_word(text, skill) or skill.lower() in tags
                ):
                    taken.add(skill.lower())
                    specific.append(skill)

    for highlight in entry.get("highlights", []):
        for group in groups:
            for skill in group.get("skills", []):
                if skill.lower() not in taken and _mentions(highlight, skill):
                    taken.add(skill.lower())
                    loose.append(skill)

    line = specific + loose
    return [
        skill
        for skill in line
        if not any(
            len(other) < len(skill) and other.lower() in skill.lower() for other in line
        )
    ]


def _slugify(category: str) -> str:
    slug = "".join(c if c.isalnum() else "-" for c in category.lower())
    return slug.strip("-")


def _evidence(used_at: list[str]) -> str:
    """'First employer +N', the compact form the booted rows carry."""
    return f"{used_at[0]} +{len(used_at) - 1}" if len(used_at) > 1 else used_at[0]


def _skills_tabs(cv: dict) -> str:
    groups = list(cv.get("skillGroups", []))
    experience = cv.get("experience", [])
    ordered = (
        [g for g in groups if g["category"] in _LEAD_CATEGORIES]
        + [g for g in groups if g["category"] not in _LEAD_CATEGORIES]
    )

    def panel(group: dict) -> str:
        slug = _slugify(group["category"])
        cited: list[tuple[str, list[str]]] = []
        listed: list[str] = []
        for skill in group.get("skills", []):
            used_at = _employers_using(skill, experience)
            cited.append((skill, used_at)) if used_at else listed.append(skill)

        # The cited-row arrow svg mirrors SkillMatrix.razor's (the dock icons'
        # stroke language); the evidence window's cell mirrors its wrapper.
        arrow = (
            '<span class="skills-row__arrow" aria-hidden="true">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M5 12h14"></path><path d="m12 5 7 7-7 7"></path></svg></span>'
        )
        rows = "".join(
            f'<li class="skills-row" title="{e(" · ".join(used_at))}">'
            f"{arrow}"
            f'<span class="skills-row__name">{e(skill)}</span>'
            f'<span class="skills-row__where">{e(_evidence(used_at))}</span>'
            f'<span class="visually-hidden">, used at {e(", ".join(used_at))}</span>'
            "</li>"
            for skill, used_at in cited
        )
        also = (
            f'<p class="skills-also">{e(" · ".join(listed))}</p>' if listed else ""
        )

        counts: list[list] = []  # [employer, count], first-seen order
        for _, used_at in cited:
            for employer in used_at:
                for pair in counts:
                    if pair[0].lower() == employer.lower():
                        pair[1] += 1
                        break
                else:
                    counts.append([employer, 1])

        window = ""
        if cited:
            lines = "".join(
                f'<p class="hl-window__line hl-window__line--muted">'
                f"{e(employer)} · {count}</p>"
                for employer, count in counts
            )
            window = (
                '<div class="skills-panel__evidence">'
                '<span class="hl-glow skills-panel__glow" aria-hidden="true"></span>'
                '<div class="hl-window skills-panel__window">'
                '<div class="hl-window__bar">'
                '<div class="hl-window__dots"><i></i><i></i><i></i></div>'
                # A fixed title, as SkillMatrix.razor's. It once carried the category's
                # slug, and its runs of dashes (architecture---patterns.log) were
                # longer than the bar on a phone.
                '<span class="hl-window__title">By employer</span></div>'
                '<div class="hl-window__log skills-window__log">'
                f"{lines}"
                f'<p class="hl-window__result">◆ {len(cited)} skill{"" if len(cited) == 1 else "s"} '
                f'used at {len(counts)} employer{"" if len(counts) == 1 else "s"}</p>'
                "</div></div></div>"
            )

        cited_rows = f'<ul class="skills-rows">{rows}</ul>' if rows else ""

        return (
            f'<section class="hl-tabs__panel" data-hl-panel="{e(slug)}">'
            '<div class="skills-panel__copy">'
            f'<h3 class="hl-h3">{e(group["category"])}</h3>'
            f"{cited_rows}{also}</div>{window}</section>"
        )

    tabs = "".join(
        f'<button class="hl-tabs__tab" type="button" data-hl-tab="{_slugify(g["category"])}">'
        f'{e(g["category"])}</button>'
        for g in ordered
    )
    panels = "".join(panel(g) for g in ordered)

    return (
        '<section class="section" id="skills">'
        '<div class="hl-container section__frame">'
        '<header class="section__head" data-hl-reveal>'
        '<h2 class="hl-h2"><span class="hl-dim">Skills,</span> with the work that backs them</h2>'
        '<p class="hl-lead">Anyone can list a technology. Where a skill shows up in my '
        "work history, the employers are named beside it.</p>"
        "</header>"
        '<div class="hl-tabs skills-tabs" data-hl-tabs data-hl-autoplay="86400000">'
        f'<div class="hl-tabs__list" hidden>{tabs}</div>'
        f"{panels}"
        '<div class="hl-tabs__controls" hidden>'
        f'<span class="hl-tabs__count">1 / {len(ordered)}</span>'
        "</div></div></div></section>"
    )


# --------------------------------------------------------------------------------------
# /styleguide — the kit, mirrored
# --------------------------------------------------------------------------------------
# The static mirror of Pages/StyleGuide.razor: the same sections, the same sg-*
# classes (app.css styles both copies) and the same real content read from cv.json.
# Like the shell header this is deliberate duplication — the page renders here for
# the no-runtime visitor, and from Blazor after boot; change both. The token lists
# and easing constants mirror StyleGuide.razor's static arrays, which mirror the
# vendored kit's tokens: when the kit is re-synced, keep all of them in step.

SG_COLOR_TOKENS = [
    "--hl-bg", "--hl-surface-1", "--hl-surface-2", "--hl-surface-3", "--hl-surface-4",
    "--hl-line", "--hl-line-soft", "--hl-line-faint",
    "--hl-text-1", "--hl-text-2", "--hl-text-3", "--hl-text-4", "--hl-text-5",
    "--hl-accent", "--hl-accent-bright", "--hl-accent-teal", "--hl-accent-wash", "--hl-accent-edge",
    "--hl-info", "--hl-warn", "--hl-warn-wash", "--hl-gold", "--hl-violet",
    "--hl-action-bg", "--hl-action-ink", "--hl-header-bg", "--hl-veil", "--hl-raise", "--hl-edge-bright", "--hl-ghost-bg",
]

SG_GRADIENT_TOKENS = [
    "--hl-glow-accent", "--hl-glow-gold", "--hl-glow-violet", "--hl-wash-top",
    "--hl-lit-x", "--hl-lit-y", "--hl-lit-compare", "--hl-sheen", "--hl-hero-mesh",
]

SG_EASES = [
    ("--hl-ease-standard", 0.4, 0.0, 0.2, 1.0),
    ("--hl-ease-out", 0.0, 0.0, 0.2, 1.0),
    ("--hl-ease-reveal", 0.2, 0.8, 0.2, 1.0),
    ("--hl-ease-expo", 0.22, 1.0, 0.36, 1.0),
    ("--hl-ease-pop", 0.2, 0.9, 0.3, 1.2),
]

SG_SPACES = [4, 6, 8, 10, 12, 16, 20, 24, 40, 56, 80]

SG_RADII = [
    ("--hl-r-pill", "9999px"),
    ("--hl-r-window", "16px"),
    ("--hl-r-card", "12px"),
    ("--hl-r-panel", "10px"),
    ("--hl-r-chip-sq", "6px"),
    ("--hl-r-xs", "3px"),
]

SG_SHADOWS = ["--hl-shadow-deep", "--hl-shadow-window", "--hl-glow-lift", "--hl-glow-chip", "--hl-glow-dot"]

SG_ENTRANCES = [
    ("sg-kf-rise", "sg-kf--rise", "hl-rise", "700ms · reveal ease"),
    ("sg-kf-scene", "sg-kf--scene", "hl-scene-in", "800ms · expo ease"),
    ("sg-kf-line", "sg-kf--line", "hl-line-in", "300ms · out ease"),
    ("sg-kf-pop", "sg-kf--pop", "hl-pop-in", "500ms · pop ease"),
]


def _sg_swatch(token: str, gradient: bool = False) -> str:
    chip = (
        f'<span class="sg-swatch__chip sg-swatch__grad" style="background-image: var({token})"></span>'
        if gradient
        else f'<span class="sg-swatch__chip" style="background: var({token})"></span>'
    )
    # The value <small> is filled by js/styleguide.js once the runtime boots; the
    # swatch itself is the var(), so it always renders — in both themes, no JS.
    return f'<div class="sg-swatch">{chip}<code>{token}</code><small data-sg-token="{token}"></small></div>'


def _sg_ease_path(x1: float, y1: float, x2: float, y2: float) -> str:
    """The curve as SVG path points — 41 samples, y flipped, one decimal."""
    def bez(a: float, b: float, t: float) -> float:
        return 3 * (1 - t) ** 2 * t * a + 3 * (1 - t) * t**2 * b + t**3

    points = []
    for i in range(41):
        t = i / 40
        points.append(f"{bez(x1, x2, t) * 100:.1f},{100 - bez(y1, y2, t) * 100:.1f}")
    return " L ".join(points)


def _month_abbr(year_month: str) -> str:
    """'2024-11' -> 'Nov 2024' — DateRange.ToShortDisplayString's static half."""
    year, month = year_month.split("-")
    names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
             "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{names[int(month) - 1]} {year}"


def _short_period(period: dict) -> str:
    end = _month_abbr(period["end"]) if period.get("end") else "Present"
    return f"{_month_abbr(period['start'])} – {end}"


def _sg_tabs(cv: dict) -> str:
    """Two real skill groups in the kit's tabs contract, evidence rows included."""
    groups = list(cv.get("skillGroups", []))[:2]
    experience = cv.get("experience", [])

    def panel(group: dict) -> str:
        slug = _slugify(group["category"])
        cited: list[tuple[str, list[str]]] = []
        listed: list[str] = []
        for skill in group.get("skills", []):
            used_at = _employers_using(skill, experience)
            cited.append((skill, used_at)) if used_at else listed.append(skill)

        # The same authored arrow the skills section's rows carry (SkillMatrix's).
        arrow = (
            '<span class="skills-row__arrow" aria-hidden="true">'
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
            'stroke-linecap="round" stroke-linejoin="round">'
            '<path d="M5 12h14"></path><path d="m12 5 7 7-7 7"></path></svg></span>'
        )
        rows = "".join(
            f'<li class="skills-row" title="{e(" · ".join(used_at))}">'
            f"{arrow}"
            f'<span class="skills-row__name">{e(skill)}</span>'
            f'<span class="skills-row__where">{e(_evidence(used_at))}</span>'
            "</li>"
            for skill, used_at in cited
        )
        cited_rows = f'<ul class="skills-rows">{rows}</ul>' if rows else ""
        also = f'<p class="skills-also">{e(" · ".join(listed))}</p>' if listed else ""

        return (
            f'<section class="hl-tabs__panel" data-hl-panel="{e(slug)}">'
            '<div class="skills-panel__copy">'
            f'<h3 class="hl-h3">{e(group["category"])}</h3>'
            f"{cited_rows}{also}</div></section>"
        )

    tabs = "".join(
        f'<button class="hl-tabs__tab" type="button" data-hl-tab="{_slugify(g["category"])}">'
        f'{e(g["category"])}</button>'
        for g in groups
    )
    panels = "".join(panel(g) for g in groups)

    # One day of autoplay and no ring: the note above the skills tabs says why.
    return (
        '<div class="hl-tabs" data-hl-tabs data-hl-autoplay="86400000">'
        f'<div class="hl-tabs__list" hidden>{tabs}</div>'
        f"{panels}"
        '<div class="hl-tabs__controls" hidden>'
        f'<span class="hl-tabs__count">1 / {len(groups)}</span>'
        "</div></div>"
    )


def styleguide_body(cv: dict) -> str:
    """The static /styleguide page: StyleGuide.razor's sections, class for class."""
    profile = cv["profile"]
    studies = _ordered_studies(cv)
    first = studies[0] if studies else None
    second = studies[1] if len(studies) > 1 else None
    roles = sorted(
        cv.get("experience", []),
        key=lambda entry: entry["period"]["start"],
        reverse=True,
    )

    colors = "".join(_sg_swatch(t) for t in SG_COLOR_TOKENS)
    gradients = "".join(_sg_swatch(t, gradient=True) for t in SG_GRADIENT_TOKENS)

    def typerow(token: str, sample: str, sample_class: str = "") -> str:
        cls = f' class="{sample_class}"' if sample_class else ""
        return f'<div class="sg-typerow"><code>{token}</code><span{cls}>{e(sample)}</span></div>'

    short_title = (first.get("shortTitle") or first["title"]) if first else ""
    typerows = (
        typerow("--hl-type-display", "I make the architecture decisions, then I write the code.", "hl-display")
        + typerow("--hl-type-h2", "Selected work, in depth", "hl-h2")
        + typerow("--hl-type-h3", cv["skillGroups"][0]["category"] if cv.get("skillGroups") else "", "hl-h3")
        + typerow("--hl-type-h4", short_title, "hl-h4")
        + typerow(
            "--hl-type-lead",
            "Anyone can list a technology. Where a skill shows up in my work history, "
            "the employers are named beside it.",
            "hl-lead",
        )
        + typerow("--hl-type-body", _first_sentence(first.get("summary", "")) if first else "", "hl-body")
        + typerow("--hl-type-label", _short_period(roles[0]["period"]) if roles else "", "hl-label")
        + typerow("--hl-type-term", f"open {first['slug']}" if first else "", "sg-term")
        + typerow("--hl-type-cta", "Read the CV", "sg-cta")
    )

    spaces = "".join(
        '<div class="sg-space">'
        f'<span class="sg-space__bar" style="width: var(--hl-space-{px})"></span>'
        f'<code class="sg-mono">--hl-space-{px} · {px}px</code></div>'
        for px in SG_SPACES
    )

    radii = "".join(
        f'<div class="sg-swatch"><span class="sg-radius" style="border-radius: var({token})"></span>'
        f"<code>{token}</code><small>{value}</small></div>"
        for token, value in SG_RADII
    )

    shadows = "".join(
        "<div class=\"sg-shadow\">"
        + (
            '<span class="hl-dot sg-shadow__dot"></span>'
            if token == "--hl-glow-dot"
            else f'<span class="sg-shadow__cast" style="box-shadow: var({token})"></span>'
        )
        + f'<code class="sg-mono">{token}</code></div>'
        for token in SG_SHADOWS
    )

    eases = "".join(
        f'<div class="sg-ease" data-sg-ease="{token}">'
        '<svg viewBox="0 0 100 100" aria-hidden="true">'
        '<rect x="0" y="0" width="100" height="100" fill="none" stroke="var(--hl-line)" '
        'stroke-width="1" vector-effect="non-scaling-stroke"></rect>'
        f'<path d="M {_sg_ease_path(x1, y1, x2, y2)}" fill="none" stroke="var(--hl-accent)" '
        'stroke-width="2" vector-effect="non-scaling-stroke"></path>'
        "</svg>"
        f"<code>{token}<br />cubic-bezier({x1}, {y1}, {x2}, {y2})</code>"
        "</div>"
        for token, x1, y1, x2, y2 in SG_EASES
    )

    entrances = "".join(
        f'<div class="sg-kf"><div class="sg-kf__stage">'
        f'<div class="sg-kf__box {box_class} is-anim" id="{element_id}"></div></div>'
        f'<button class="hl-chip" type="button" data-sg-replay data-sg-target="{element_id}" '
        f'data-sg-class="is-anim">Replay</button>'
        f'<p class="sg-kf__caption"><b>{name}</b>{meta}</p></div>'
        for element_id, box_class, name, meta in SG_ENTRANCES
    )

    buttons = (
        '<div class="sg-row" data-hl-reveal">'
        '<a class="hl-btn hl-btn--primary" href="/cv">Read the CV</a>'
        '<a class="hl-btn hl-btn--ghost" href="/#work">See the work</a>'
        '<a class="hl-btn hl-btn--primary hl-btn--sm" href="/cv">CV</a>'
        '<a class="hl-btn hl-btn--ghost hl-btn--sm" href="/testimonials">Testimonials</a>'
        '<button class="hl-btn hl-btn--primary" type="button" aria-disabled="true">Disabled</button>'
        '<button class="hl-btn hl-btn--ghost" type="button" aria-disabled="true">Disabled ghost</button>'
        "</div>"
    )

    # The badge carries the vendored commit post-boot (StyleGuide.razor reads
    # kit/VERSION over HTTP); statically it claims only "kit", never a guess.
    chips = ""
    compare = ""
    cards = ""
    console = ""
    if first:
        display = first.get("shortTitle") or first["title"]
        second_display = (second.get("shortTitle") or second["title"]) if second else display
        # The run chip is a button, as StyleGuide.razor's: the kit writes aria-pressed
        # on a chip, which a link may not carry. The two spans beside it are the
        # pressed and disabled looks as static specimens, so neither carries
        # aria-pressed either: on a span with no role it is not allowed.
        chips = (
            f'<div class="sg-row" data-hl-reveal>'
            f'<button class="hl-chip" type="button" data-hl-run="{e(first["slug"])}" '
            f'title="{e(display)}" aria-label="Preview: {e(display)}">'
            f'<span class="hl-chip__label">{e(display)}</span></button>'
            f'<span class="hl-chip is-active"><span class="hl-chip__label">{e(display)}</span></span>'
            f'<span class="hl-chip" aria-disabled="true"><span class="hl-chip__label">{e(second_display)}</span></span>'
            '<span class="hl-badge">kit</span>'
            '<span class="hl-badge"><span class="hl-dot" aria-hidden="true"></span> live</span>'
            "</div>"
        )
        cards = (
            '<div class="sg-cards" data-hl-reveal">'
            f'<div class="hl-card"><h4 class="hl-h4">{e(display)}</h4>'
            f'<p class="hl-body">{e(first.get("summary", ""))}</p></div>'
            + (
                f'<div class="hl-card hl-card--featured"><h4 class="hl-h4">{e(second_display)}</h4>'
                f'<p class="hl-body">{e(second.get("summary", ""))}</p></div>'
                if second
                else ""
            )
            + "</div>"
        )
        compare = (
            '<div class="hl-compare" data-hl-reveal>'
            '<div class="hl-compare__from"><h4 class="hl-h4">The problem</h4>'
            f'<p class="hl-body">{e(first.get("problem", ""))}</p></div>'
            '<div class="hl-compare__to"><h4 class="hl-h4">Outcome</h4>'
            f'<p class="hl-body">{e((first.get("outcomes") or [""])[0])}</p></div>'
            "</div>"
        )
        # The trimmed console reuses the hero mirror verbatim, fed two studies.
        console = f'<div class="sg-console">{_hero_console(studies[:2])}</div>'

    facts = [
        ("Timezone", profile.get("timezone")),
        ("Availability", profile.get("availability")),
        ("Working arrangement", profile.get("relocation")),
        ("Languages", " · ".join(profile.get("languages", [])) or None),
    ]
    facts_grid = (
        '<dl class="hl-grid sg-facts" data-hl-reveal>'
        + "".join(
            f'<div class="hl-cell"><dt class="hl-label">{e(label)}</dt><dd>{e(value)}</dd></div>'
            for label, value in facts
            if value
        )
        + "</dl>"
    )

    rails = "".join(
        '<div class="hl-rail" data-hl-reveal>'
        '<span class="hl-rail__bar" aria-hidden="true"></span>'
        f'<p class="hl-label"><span class="hl-key">{e(_short_period(role["period"]))}</span> · '
        f'{e(role["company"])}</p>'
        f'<p class="hl-body">{e(role["role"])}</p>'
        "</div>"
        for role in roles[:2]
    )

    def sub(title: str) -> str:
        return f'<h3 class="hl-h3 sg-sub">{title}</h3>'

    def section(rest: str, *inner: str) -> str:
        return (
            '<section class="section">'
            '<div class="hl-container section__frame">'
            f'<header class="section__head" data-hl-reveal>'
            f'<h2 class="hl-h2"><span class="hl-dim">The</span> {rest}</h2>'
            "</header>"
            + "".join(inner)
            + "</div></section>"
        )

    return (
        # The intro statically omits the commit clause — StyleGuide.razor reads
        # kit/VERSION at runtime; at prerender time there is nothing to read.
        '<section class="section"><div class="hl-container section__frame">'
        '<header class="section__head" data-hl-reveal>'
        '<h1 class="hl-display"><span class="hl-dim">Hairline,</span> as this site uses it</h1>'
        '<p class="hl-lead">The tokens and components on this page come from Hairline, a design '
        "kit that lives in its own repository and is vendored into this one.</p>"
        '<a class="hl-btn hl-btn--ghost sg-back" href="/">Back to the portfolio</a>'
        "</header></div></section>"
        + section("colour", f'<div class="sg-grid" data-hl-reveal>{colors}</div>')
        + section("gradients and glows", f'<div class="sg-grid" data-hl-reveal>{gradients}</div>')
        + section("type", f"<div data-hl-reveal>{typerows}</div>")
        + section(
            "space, radius and shadow",
            sub("Space") + f'<div class="sg-stack" data-hl-reveal>{spaces}</div>',
            sub("Radius") + f'<div class="sg-grid sg-grid--tight" data-hl-reveal>{radii}</div>',
            sub("Shadow") + f'<div class="sg-grid sg-grid--tiles" data-hl-reveal>{shadows}</div>',
        )
        + section(
            "motion",
            sub("Easing") + f'<div class="sg-eases" data-hl-reveal>{eases}</div>',
            sub("Entrances") + f'<div class="sg-kfs" data-hl-reveal>{entrances}</div>',
        )
        + section(
            "components",
            sub("Buttons") + buttons,
            sub("Chips, badge, live dot") + chips,
            sub("Cards") + cards,
            sub("Ruled grid") + facts_grid,
            sub("Compare") + compare,
            sub("Rail") + f'<div class="sg-rails">{rails}</div>',
            sub("Tabs") + _sg_tabs(cv),
            sub("Console") + console,
        )
        + section(
            "events",
            '<div class="sg-eventlog" id="sg-eventlog" data-hl-reveal>'
            '<p class="sg-eventlog__line" data-sg-log-placeholder>waiting for events…</p>'
            "</div>",
        )
    )


# --------------------------------------------------------------------------------------
# The home page below the marquee, mirrored
# --------------------------------------------------------------------------------------
# The static mirrors of Home.razor's own sections and of the three components it
# composes: CaseStudyPanel.razor, CareerTimeline.razor and Credentials.razor. Each
# follows the booted page's text, headings, links and order, and none of its looks.
# The looks are scoped CSS (CaseStudyPanel.razor.css, CareerTimeline.razor.css,
# Credentials.razor.css, Home.razor.css), which cannot reach a copy built here, so a
# mirror uses only the elements the .prerendered rules in app.css style, and no class
# beyond the two layout needs: prerendered and visually-hidden. Change both sides
# together. site_audit.py reads a drift as the saved page lacking the booted page's text.
#
# The page is two .prerendered blocks, not one. Home.razor puts Selected work ahead of
# the skills tabs and the rest of the page after them, and that order is part of the
# page: a deep link to #work has to land on Selected work before the runtime arrives,
# not on whichever section sits at that offset.


def _reading_copy(source: str) -> str:
    """A Mermaid source as ArchitectureDiagram.razor's ReadingCopy prints it.

    Mermaid breaks a node label with a literal br tag. The booted page's hidden reading
    copy turns every one into a line break and changes nothing else, so the saved page
    must carry that same string: site_audit.py compares the two.

    >>> _reading_copy("A[Client<br/>9 countries] --> B")
    'A[Client\\n9 countries] --> B'
    """
    return source.replace("<br/>", "\n")


def _block(*parts: str) -> str:
    """The elements of one block, one per line; a part that is absent leaves no empty line.

    The line breaks are load-bearing for a reader of textContent (site_audit.py among
    them): where one element ends and the next begins it gets no space of its own, and
    two addresses in a list read as one run of text.
    """
    return "\n".join(part for part in parts if part)


def _items(items: list[str]) -> str:
    """List items with a line break between them (see _block for why it matters)."""
    return "\n".join(f"<li>{e(item)}</li>" for item in items)


def _featured_study(study: dict) -> str:
    """CaseStudyPanel.razor for the study that leads, as a plain document.

    The panel's headings are "The problem" and "Outcome" and it labels its links
    "Check it yourself" (CaseStudyPanel.razor). Here each is a heading that stands on
    its own in a document read without the panel's two-sided layout, in the panel's
    words: the saved page and the booted panel read the same.
    """
    path = f'/work/{study["slug"]}'
    url = e(path)
    evidence = _block(
        *(
            f'<li><a href="{e(link["url"])}" target="_blank" rel="noopener">{e(link["label"])}</a></li>'
            for link in study.get("evidence") or []
        )
    )
    outcomes = study.get("outcomes") or []
    stack = study.get("stack") or []
    diagram = study.get("mermaidDiagram") or ""
    # The write-up button renders only where it goes somewhere the case-study link does
    # not (CaseStudyPanel.razor): two pills to one address read as padding.
    writeup = (study.get("writeupUrl") or "").strip()

    return _block(
        "<article>",
        f'<a href="{url}"><h3>{e(study["title"])}</h3></a>',
        f"<p>{e(_organisation(study))}</p>",
        f'<p>{e(study.get("summary", ""))}</p>',
        "<h3>The problem</h3>",
        f'<p>{e(study.get("problem", ""))}</p>',
        "<h3>Outcome</h3>" if outcomes else "",
        f"<ul>\n{_items(outcomes)}\n</ul>" if outcomes else "",
        "<h3>Check it yourself</h3>" if evidence else "",
        f"<ul>\n{evidence}\n</ul>" if evidence else "",
        f"<p>{e(', '.join(stack))}</p>" if stack else "",
        # The booted reading copy's own class: clipped to nothing, never display or
        # visibility hidden. site_audit.py reports a hidden block as hidden main text.
        f'<pre class="visually-hidden">{e(_reading_copy(diagram))}</pre>' if diagram.strip() else "",
        f'<p><a href="{url}">Read the case study</a></p>',
        f'<p><a href="{e(writeup)}">Full technical write-up</a></p>' if writeup and writeup != path else "",
        "</article>",
    )


def _study_row(study: dict) -> str:
    """Home.razor's index row: the whole row is the link to the study's page."""
    outcomes = study.get("outcomes") or []
    link = _block(
        f'<h3>{e(study.get("shortTitle") or study["title"])}</h3>',
        f'<p>{e(study.get("organisation") or "")}</p>',
        f'<p>{e(study.get("summary", ""))}</p>',
        f"<p>{e(outcomes[0])}</p>" if outcomes else "",
    )
    return f'<li><a href="/work/{e(study["slug"])}">\n{link}\n</a></li>'


def selected_work(cv: dict) -> str:
    """Home.razor's #work section: the first study by display order in full,
    then one linked row per remaining study."""
    studies = _ordered_studies(cv)
    rows = _block(*(_study_row(study) for study in studies[1:]))
    return _block(
        '<section id="work">',
        "<h2>Selected work, in depth</h2>",
        _featured_study(studies[0]) if studies else "",
        f"<ol>\n{rows}\n</ol>" if rows else "",
        "</section>",
    )


# CareerSummary.cs, as the timeline's lede reads it. Dates stay the 'YYYY-MM' strings
# cv.json carries, which order and compare exactly as the months they name. CHANGE BOTH.


def _months_until(start: str, end: str) -> int:
    """Whole months from one 'YYYY-MM' up to a later one, never negative (YearMonth.MonthsUntil)."""
    def absolute(value: str) -> int:
        year, month = value.split("-")
        return int(year) * 12 + int(month)

    return max(0, absolute(end) - absolute(start))


def _total_months(experience: list[dict], as_of: str) -> int:
    """CareerSummary.TotalExperienceInMonths: the role spans as one union, in months.

    An open role is measured to `as_of`. Summing each role would count a period with
    concurrent roles twice, so the spans are merged before anything is added.

    >>> _total_months([{"period": {"start": "2023-01", "end": "2023-07"}},
    ...                {"period": {"start": "2024-01", "end": "2024-04"}}], "2026-09")
    9
    >>> _total_months([{"period": {"start": "2023-01", "end": "2024-01"}},
    ...                {"period": {"start": "2023-07", "end": "2024-07"}}], "2026-09")
    18
    >>> _total_months([{"period": {"start": "2026-03"}}], "2026-09")
    6
    >>> _total_months([], "2026-09")
    0
    """
    spans = sorted(
        (entry["period"]["start"], entry["period"].get("end") or as_of) for entry in experience
    )
    if not spans:
        return 0

    total = 0
    current_start, current_end = spans[0]
    for start, end in spans[1:]:
        if start <= current_end:
            # Overlapping or contiguous: the span is extended, never added to.
            current_end = max(current_end, end)
        else:
            total += _months_until(current_start, current_end)
            current_start, current_end = start, end

    return total + _months_until(current_start, current_end)


def _experience_phrase(experience: list[dict], as_of: str) -> str:
    """CareerSummary.ExperiencePhrase: the figure the timeline's lede opens with.

    >>> _experience_phrase([{"period": {"start": "2023-03"}}], "2026-09")
    '3.5+ years'
    >>> _experience_phrase([{"period": {"start": "2024-09"}}], "2026-09")
    '2+ years'
    >>> _experience_phrase([{"period": {"start": "2026-08"}}], "2026-09")
    '1 month'
    >>> _experience_phrase([{"period": {"start": "2026-01"}}], "2026-09")
    '8 months'
    """
    months = _total_months(experience, as_of)
    years, remainder = divmod(months, 12)
    if years == 0:
        return f"{months} month" + ("" if months == 1 else "s")
    return f"{years}.5+ years" if remainder >= 6 else f"{years}+ years"


def _reverse_chronological(experience: list[dict]) -> list[dict]:
    """CareerSummary.InReverseChronologicalOrder: roles newest first, an ongoing one first of all.

    >>> [role["company"] for role in _reverse_chronological([
    ...     {"company": "PS Digital", "period": {"start": "2023-03", "end": "2024-07"}},
    ...     {"company": "Andalusia", "period": {"start": "2025-11"}},
    ...     {"company": "MEEM", "period": {"start": "2024-07", "end": "2024-11"}},
    ... ])]
    ['Andalusia', 'MEEM', 'PS Digital']
    """
    def newest(entry: dict) -> tuple:
        period = entry["period"]
        return (not period.get("end"), period.get("end") or period["start"], period["start"])

    return sorted(experience, key=newest, reverse=True)


def _employers(experience: list[dict]) -> list[str]:
    """CareerSummary.Employers: each employer once, newest first."""
    seen: list[str] = []
    for entry in _reverse_chronological(experience):
        if entry["company"].lower() not in [company.lower() for company in seen]:
            seen.append(entry["company"])
    return seen


def _timeline_point(highlight: dict) -> str:
    """One bullet as CareerTimeline.razor prints it: the text, then its metric when it has one."""
    metric = highlight.get("metric")
    text = highlight.get("text") or ""
    return f"{text} {metric}" if metric and metric.strip() else text


def _timeline(cv: dict, as_of: str) -> str:
    """CareerTimeline.razor: the lede with the derived figure, then one block per role.

    The booted page shows three bullets and puts the rest behind a disclosure. A document
    has no disclosure without script, so every bullet is printed."""
    experience = cv.get("experience", [])
    roles = _reverse_chronological(experience)
    groups = cv.get("skillGroups", [])

    entries = ""
    for index, entry in enumerate(roles):
        period = entry["period"]
        # The two marks the booted rail carries as badges, as words after the dates: the
        # one role still in progress, and a role at an employer sat further down the list.
        marks = [] if period.get("end") else ["Current"]
        if any(later["company"].lower() == entry["company"].lower() for later in roles[index + 1:]):
            marks.append("Returned Dec 2025 to Mar 2026")
        dates = _short_period(period) + "".join(f" ({mark})" for mark in marks)
        location = entry.get("location")
        company = entry["company"] + ("" if location is None else f" · {location}")
        stack = _role_stack(entry, groups)[:STACK_LINE_LIMIT]
        points = [_timeline_point(highlight) for highlight in entry.get("highlights", [])]

        entries += _block(
            "<article>",
            f"<h3>{e(entry['role'])}</h3>",
            f"<p>{e(company)}</p>",
            f"<p>{e(dates)}</p>",
            f"<p>Stack - {e(' · '.join(stack))}</p>" if stack else "",
            f"<ul>\n{_items(points)}\n</ul>" if points else "",
            "</article>",
        ) + "\n"

    return _block(
        '<section id="timeline">',
        "<h2>Experience</h2>",
        f"<p>{e(_experience_phrase(experience, as_of))} across {len(_employers(experience))} employers.</p>",
        entries,
        "</section>",
    )


def _credentials(cv: dict) -> str:
    """Credentials.razor: the awards, then education and the certifications, under its headings.

    The booted page keeps the certification tail behind a disclosure. Every one is
    printed here, the set the printed CV keeps first."""
    awards = _block(
        *(
            _block(
                "<article>",
                f"<h3>{e(award['title'])}</h3>",
                f"<p>{e(award['issuer'])}</p>",
                f"<p>{e(award['description'])}</p>" if (award.get("description") or "").strip() else "",
                "</article>",
            )
            for award in cv.get("awards", [])
        )
    )

    def education_row(entry: dict) -> str:
        in_progress = "" if entry["period"].get("end") else " (In progress)"
        return _block(
            "<li>",
            f"<p>{e(entry['credential'])}</p>",
            f"<p>{e(entry['institution'])} · {e(_short_period(entry['period']))}{in_progress}</p>",
            "</li>",
        )

    education = _block(
        *(education_row(entry) for entry in sorted(
            cv.get("education", []), key=lambda entry: entry["period"]["start"], reverse=True
        ))
    )

    certifications = cv.get("certifications", [])
    featured: list[dict] = []
    rest: list[dict] = []
    for certification in certifications:
        (featured if certification.get("isFeatured") else rest).append(certification)

    def newest_first(certs: list[dict]) -> list[dict]:
        # OrderByDescending(Awarded): one without a date sorts last.
        return sorted(certs, key=lambda cert: cert.get("awarded") or "", reverse=True)

    def certification_row(certification: dict) -> str:
        awarded = f" · {_month_abbr(certification['awarded'])}" if certification.get("awarded") else ""
        return _block(
            "<li>",
            f"<p>{e(certification['name'])}</p>",
            f"<p>{e(certification['issuer'])}{e(awarded)}</p>",
            "</li>",
        )

    rows = _block(
        *(certification_row(cert) for cert in newest_first(featured) + newest_first(rest))
    )

    return _block(
        '<section id="credentials">',
        "<h2>Recognition, education, and certifications</h2>",
        awards,
        "<h3>Education</h3>" if education else "",
        f"<ul>\n{education}\n</ul>" if education else "",
        f"<h3>Certifications ({len(certifications)})</h3>",
        f"<ul>\n{rows}\n</ul>" if rows else "",
        "</section>",
    )


def _contact(cv: dict) -> str:
    """Home.razor's #contact section: the ways to make contact, then the facts a
    recruiter asks for in a first reply. Every field is optional, as there."""
    profile = cv["profile"]
    email = e(profile["email"])
    # One link carrying the verb and the address, as the booted button does: same href
    # and same text, which is what boot.js matches a focused control by after the swap.
    actions = [
        f'<li><a href="mailto:{email}">Email me {email}</a></li>',
        '<li><a href="/cv">Read the CV</a></li>',
    ]
    # target keeps these two out of Blazor's router once it has booted (Home.razor).
    if (profile.get("linkedIn") or "").strip():
        actions.append(
            f'<li><a href="{e(profile["linkedIn"])}" target="_blank" rel="noopener">LinkedIn</a></li>'
        )
    actions.append(
        f'<li><a href="/{CV_PDF_NAME}" target="_blank" rel="noopener" download>'
        "Download CV (PDF)</a></li>"
    )

    timezone = profile.get("timezone")
    overlap = profile.get("workingOverlap")
    facts: list[tuple[str, str | None]] = [
        ("Availability", profile.get("availability")),
        ("Working arrangement", profile.get("relocation")),
        ("Languages", " · ".join(profile.get("languages") or [])),
    ]
    if (timezone or "").strip():
        # The timezone and the working overlap are joined as one string (Home.razor):
        # the seam between two expressions is where the space used to go missing.
        facts.insert(
            0, ("Timezone", timezone + (f" - {overlap}" if (overlap or "").strip() else ""))
        )
    fact_list = _block(
        *(f"<li>{e(label)}: {e(value or '')}</li>" for label, value in facts if (value or "").strip())
    )

    return _block(
        '<section id="contact">',
        "<h2>Open to senior .NET engineer roles</h2>",
        "<p>Email is the quickest way to reach me.</p>",
        f"<ul>\n{_block(*actions)}\n</ul>",
        f"<ul>\n{fact_list}\n</ul>" if fact_list else "",
        "</section>",
    )


def home_pre_body(cv: dict) -> str:
    """The home route's hero and marquee (full-bleed), then Selected work and the skills
    tabs, in Home.razor's order."""
    studies = _ordered_studies(cv)
    figures_data = _hero_figures(cv)
    figures = "".join(_figure_cell(label, value) for label, value in figures_data)

    # The pitch is Hero.razor's, word for word. It carries no figure: the numbers on this
    # page are the key figures under it.
    pitch = (
        "At Andalusia, I moved a hospital system's blood bank module from distributed "
        "transactions to Temporal.io. I also built the AI-assisted workflow that shortened "
        "each upgrade cycle. Before that, at PS Digital, I designed the payment API behind "
        "Texas Chicken's ordering."
    )

    return (
        '<section class="hero" aria-label="Introduction">'
        '<span class="hl-glow hero__glow" aria-hidden="true"></span>'
        '<div class="hl-container hero__grid">'
        '<div class="hero__main">'
        '<h1 class="hl-display hero__headline">'
        '<span class="hl-enter" style="--hl-enter-delay:0ms"><span class="hl-dim">I make the</span> '
        '<span class="hl-key">architecture decisions</span>,</span>'
        '<span class="hl-enter" style="--hl-enter-delay:90ms"><span class="hl-dim">then I write</span> the code.</span>'
        "</h1>"
        f'<p class="hl-lead hero__pitch hl-enter" style="--hl-enter-delay:200ms">{e(pitch)}</p>'
        '<div class="hero__actions hl-enter" style="--hl-enter-delay:300ms">'
        '<a class="hl-btn hl-btn--primary" href="/cv">Read the CV</a>'
        f'<a class="hl-btn hl-btn--ghost" href="/{CV_PDF_NAME}" target="_blank" rel="noopener" download>'
        "Download CV (PDF)</a>"
        '<a class="hl-btn hl-btn--ghost" href="/#work">See the work</a>'
        "</div>"
        f'<dl class="hl-grid hero__figures hl-enter" style="--hl-enter-delay:400ms" aria-label="Key figures">{figures}</dl>'
        "</div>"
        f"{_hero_console(studies)}"
        "</div></section>"
        f"{_tech_marquee(studies)}\n"
        # A .prerendered block of its own: render() wraps only the route's body, and
        # Home.razor puts Selected work before the skills tabs.
        f'<div class="prerendered">{selected_work(cv)}</div>\n'
        f"{_skills_tabs(cv)}"
    )


def home_body(cv: dict, testimonials: list[dict] | None = None) -> str:
    """The home route's document below the skills tabs: Home.razor's last sections, in its order."""
    # The figure is read when the page is written, and again by Home.razor when the page
    # is viewed. The two can differ only in the month a date rolls over.
    as_of = date.today().strftime("%Y-%m")

    # Mirrors the home page's testimonials band in Home.razor: three highlights, and
    # nothing at all while the data file is empty. Never an invented quote.
    highlights = (testimonials or [])[:3]
    testimonials_band = ""
    if highlights:
        figures = "".join(testimonial_figure(t) for t in highlights)
        testimonials_band = (
            '<section id="testimonials"><h2>Testimonials</h2>'
            '<p><a href="/testimonials">Read them all</a>.</p>'
            f'<div class="testimonials__grid">{figures}</div></section>'
        )

    # The leading line break keeps the block's first heading apart from the skills
    # section render() places right before it.
    return "\n" + _block(
        _timeline(cv, as_of), _credentials(cv), testimonials_band, _contact(cv)
    )


def _cv_point(highlight: dict) -> str:
    """One bullet as PrintCv.razor prints it: the text, then its metric in brackets when it has one."""
    metric = highlight.get("metric")
    text = highlight.get("text") or ""
    return f"{text} ({metric})" if metric and metric.strip() else text


def _strip_scheme(url: str) -> str:
    """PrintCv.razor's StripScheme: the scheme goes wherever it stands in the address, and so does a trailing slash.

    >>> _strip_scheme("https://github.com/Bahaa37")
    'github.com/Bahaa37'
    >>> _strip_scheme("https://bahaa37.github.io/")
    'bahaa37.github.io'
    """
    for scheme in ("https://", "http://"):
        url = re.sub(re.escape(scheme), "", url, flags=re.IGNORECASE)
    return url.rstrip("/")


def _side_projects(cv: dict) -> str:
    """PrintCv.razor's Side Projects block: one list item per project, its title in
    bold and its summary after it. Nothing while cv.json has no list or an empty one,
    as there: a CV with an empty heading is worse than one without the section.

    >>> print(_side_projects({"sideProjects": [{"title": "A CLI tool", "summary": "Imports bank files."}]}))
    <h2>Side Projects</h2>
    <ul>
    <li><strong>A CLI tool</strong>. Imports bank files.</li>
    </ul>
    >>> _side_projects({"sideProjects": []})
    ''
    """
    projects = cv.get("sideProjects") or []
    if not projects:
        return ""
    return _block(
        "<h2>Side Projects</h2>",
        "<ul>\n"
        + _block(
            *(
                f"<li><strong>{e(project['title'])}</strong>. {e(project['summary'])}</li>"
                for project in projects
            )
        )
        + "\n</ul>",
    )


def cv_action_row() -> str:
    """PrintCv.razor's action row: the only chrome the booted /cv has, so the only
    chrome the saved one gets. It sits in main ahead of the document, where the booted
    page puts it.

    The print button is a plain onclick attribute, so it works on the saved page with
    no runtime behind it. The row is no-print, as the booted one: app.css drops it
    from print, so none of it reaches paper.
    """
    return (
        '<div class="cv-actions no-print">'
        # target keeps the download out of Blazor's router once it has booted (Home.razor).
        f'<a class="hl-btn hl-btn--primary hl-btn--sm cv-download" href="/{CV_PDF_NAME}" '
        'target="_blank" rel="noopener" download>Download CV (PDF)</a>'
        '<button type="button" class="hl-btn hl-btn--ghost hl-btn--sm" onclick="window.print()">'
        "Print this page</button>"
        '<a class="hl-btn hl-btn--ghost hl-btn--sm" href="/">Back to the portfolio</a>'
        '<span>Choose &quot;Save as PDF&quot; in the dialog to get a PDF. Margins: default. '
        "Background graphics: off.</span>"
        "</div>"
    )


def cv_body(cv: dict) -> str:
    """The saved /cv: PrintCv.razor's document, as a div with the class cv around
    plain markup, section by section.

    The document is a div, never an article element. make_cv_pdf.py waits for
    `article.cv` outside a .prerendered wrapper to know that the runtime has replaced
    the saved page with its own render. A saved page that carried that element would
    read as booted, and the PDF would be printed from the saved copy, which has no
    paper layout.
    """
    profile = cv["profile"]

    # The contact line is a list, not one run of text: each address is its own item, so
    # the long ones wrap inside a narrow screen instead of widening the page.
    contact = [f"<li>{e(profile['location'])}</li>"]
    phone = profile.get("phone")
    if (phone or "").strip():
        # Profile.PhoneHref: keep the leading plus, drop everything that is not a digit.
        digits = "".join(c for c in phone if c.isdigit() or c == "+")
        contact.append(f'<li><a href="tel:{e(digits)}">{e(phone)}</a></li>')
    email = profile.get("email")
    if (email or "").strip():
        contact.append(f'<li><a href="mailto:{e(email)}">{e(email)}</a></li>')
    for key in ("linkedIn", "gitHub", "website"):
        address = profile.get(key)
        if (address or "").strip():
            contact.append(f'<li><a href="{e(address)}">{e(_strip_scheme(address))}</a></li>')

    # The availability line, every part optional, the languages last (PrintCv.razor's
    # AvailabilityLine): the separators are joined, never written in, so a missing field
    # leaves no stray bar on the page.
    parts = [
        profile.get("timezone"),
        profile.get("availability"),
        profile.get("relocation"),
        "; ".join(profile.get("languages") or []),
    ]
    availability = " | ".join(part for part in parts if (part or "").strip())

    # The long summary, not the short one: this document is read in full.
    summary = cv["summaryExtended"] if cv.get("summaryExtended") is not None else cv["summary"]

    skills = _block(
        *(
            f"<p><strong>{e(group['category'])}:</strong> {e(', '.join(group.get('skills') or []))}</p>"
            for group in cv.get("skillGroups", [])
        )
    )

    # Only the bullets and the certifications flagged featured reach the printed CV; the
    # showcase page carries the rest.
    roles = ""
    for role in _reverse_chronological(cv.get("experience", [])):
        location = role.get("location")
        meta = period_text(role["period"]) + ("" if location is None else f" | {location}")
        points = [
            _cv_point(highlight)
            for highlight in role.get("highlights", [])
            if highlight.get("isFeatured")
        ]
        roles += _block(
            "<article>",
            f"<h3>{e(role['role'])} | {e(role['company'])}</h3>",
            f"<p>{e(meta)}</p>",
            f"<ul>\n{_items(points)}\n</ul>" if points else "",
            "</article>",
        ) + "\n"

    awards = _block(
        *(
            f"<li><strong>{e(award['title'])}</strong> - {e(award['issuer'])}. "
            f"{e(award.get('description') or '')}</li>"
            for award in cv.get("awards", [])
        )
    )

    education = ""
    for entry in sorted(
        cv.get("education", []), key=lambda entry: entry["period"]["start"], reverse=True
    ):
        details = entry.get("details") or []
        education += _block(
            "<article>",
            f"<h3>{e(entry['credential'])} | {e(entry['institution'])}</h3>",
            f"<p>{e(period_text(entry['period']))}</p>",
            f"<ul>\n{_items(details)}\n</ul>" if details else "",
            "</article>",
        ) + "\n"

    certifications = cv.get("certifications", [])
    featured = [cert for cert in certifications if cert.get("isFeatured")]
    items = _block(
        *(
            f"<li>{e(cert['name'])} - {e(cert['issuer'])}"
            + (f" ({month_name(cert['awarded'])})" if cert.get("awarded") else "")
            + "</li>"
            for cert in featured
        )
    )

    note = ""
    remaining = len(certifications) - len(featured)
    if remaining > 0:
        website = (profile.get("website") or "").strip()
        where = (
            f'<a href="{e(profile["website"])}">{e(_strip_scheme(website))}</a>'
            if website
            else "the online portfolio"
        )
        note = f"<p>{remaining} more certifications, plus in-depth case studies, on the home page at {where}.</p>"

    # Side Projects follow Professional Experience, and only while cv.json has the
    # list: an empty heading promises a section that is not there.
    side_projects = _side_projects(cv)

    document = _block(
        f"<h1>{e(profile['name'])}</h1>",
        f"<p>{e(profile['title'])}</p>",
        f"<ul>\n{_block(*contact)}\n</ul>",
        f"<p>{e(availability)}</p>" if availability else "",
        "<h2>Professional Summary</h2>",
        f"<p>{e(summary)}</p>",
        "<h2>Technical Skills</h2>",
        skills,
        "<h2>Professional Experience</h2>",
        roles,
        side_projects,
        "<h2>Awards and Recognition</h2>" if cv.get("awards") else "",
        f"<ul>\n{awards}\n</ul>" if awards else "",
        "<h2>Education</h2>",
        education,
        "<h2>Certifications</h2>",
        f"<ul>\n{items}\n</ul>" if items else "",
        note,
    )
    return f'<div class="cv">\n{document}\n</div>'


def _paragraphs(text: str | None) -> list[str]:
    """CaseStudyPage.razor's Paragraphs(): long prose in cv.json marks its paragraph
    breaks with a blank line, and the booted page gives each one its own element. One
    glued block is a wall, not reasoning.

    >>> _paragraphs("First.\\n\\n\\n  Second paragraph.  \\n\\n")
    ['First.', 'Second paragraph.']
    >>> _paragraphs(None)
    []
    """
    return [part.strip() for part in (text or "").split("\n\n") if part.strip()]


def case_study_body(cv: dict, study: dict) -> str:
    """CaseStudyPage.razor for one study: its text in the booted page's order.

    The crumbs, the head with the stack chips, the problem against the outcome, What I
    did, the evidence note and links, then Previous and Next follow the Razor file: every
    line of the booted page's main text but the drawn diagram's. CaseStudyPage.razor has
    no scoped sheet; its whole look lives unscoped in app.css. So the parts whose rules
    sit on elements the .prerendered document rules leave alone keep the booted page's
    own classes (crumbs, stack chips, Previous and Next) and look as they do after boot.
    Headings and paragraphs stay bare elements, because those document rules set their
    type and would override the study's sizes; the compare boxes, the ruled evidence
    cells and the diagram window are not drawn here.

    What stands in for the architecture diagram is its source, as the booted page's
    screen-reader reading of it (ArchitectureDiagram.razor): the Mermaid text in a pre
    element with the class visually-hidden. Clipped to nothing, never display or
    visibility hidden: site_audit.py reads a hidden block as hidden main text.

    Left out on purpose: the diagram's toggle button, the console window the booted
    page draws it in, and the line under a diagram that pans. They belong to the
    picture, which the saved page does not draw.
    """
    ordered = _ordered_studies(cv)
    index = next((i for i, s in enumerate(ordered) if s["slug"] == study["slug"]), -1)
    # CaseStudyPage.razor's Select(): the neighbours in display order. The first study
    # has no Previous and the last no Next, which is right.
    previous = ordered[index - 1] if index > 0 else None
    following = ordered[index + 1] if 0 <= index < len(ordered) - 1 else None

    outcomes = study.get("outcomes") or []
    evidence = study.get("evidence") or []
    stack = study.get("stack") or []
    # The source goes in as it stands, a closing line break included: it has to equal
    # the booted reading copy character for character. Only the presence test strips.
    diagram = study.get("mermaidDiagram") or ""
    has_diagram = bool(diagram.strip())
    writeup = (study.get("writeupUrl") or "").strip()

    # The crumbs and Previous/Next keep the booted page's own classes, as the stack
    # chips do: the .prerendered document rules set type on headings and paragraphs
    # only, so these rules style this copy too and these parts keep their look across
    # the boot swap.
    neighbours = _block(
        *(
            f'<a class="hl-card study__link{kind}" href="/work/{e(neighbour["slug"])}">'
            f'<span class="study__link-label">{label}</span>'
            f'<span class="study__link-title">{e(neighbour["title"])}</span></a>'
            for label, kind, neighbour in (
                ("Previous", "", previous),
                ("Next", " study__link--next", following),
            )
            if neighbour is not None
        )
    )

    return _block(
        '<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a>'
        '<span aria-hidden="true">/</span><a href="/#work">Selected work</a></nav>',
        f"<h1>{e(study['title'])}</h1>",
        f"<p>{e(_organisation(study))}</p>",
        f"<p>{e(study.get('summary', ''))}</p>",
        (
            '<ul class="stack">\n'
            + _block(*(f'<li class="tag">{e(item)}</li>' for item in stack))
            + "\n</ul>"
        )
        if stack else "",
        "<h2>The problem</h2>",
        *(f"<p>{e(paragraph)}</p>" for paragraph in _paragraphs(study.get("problem"))),
        "<h2>Outcome</h2>" if outcomes else "",
        f"<ul>\n{_items(outcomes)}\n</ul>" if outcomes else "",
        "<h2>What I did</h2>",
        *(f"<p>{e(paragraph)}</p>" for paragraph in _paragraphs(study.get("approach"))),
        # CaseStudyPage.razor's note, so the links cannot imply more than they prove.
        "<h2>Check it yourself</h2>" if evidence else "",
        "<p>Public pages this site does not control. They show the system is live "
        "and who delivered it; the account above is what I did inside it.</p>" if evidence else "",
        (
            "<ul>\n"
            + _block(
                *(
                    f'<li><a href="{e(link["url"])}" target="_blank" rel="noopener">'
                    f"{e(link['label'])}</a></li>"
                    for link in evidence
                )
            )
            + "\n</ul>"
        ) if evidence else "",
        "<h2>Architecture</h2>" if has_diagram else "",
        f'<pre class="visually-hidden">{e(_reading_copy(diagram))}</pre>' if has_diagram else "",
        f'<p><a class="hl-btn hl-btn--primary hl-btn--sm" href="{e(writeup)}">'
        "Read the full technical write-up</a></p>" if writeup else "",
        f'<nav class="study__nav" aria-label="Other case studies">\n{neighbours}\n</nav>'
        if neighbours else "",
    )


# --------------------------------------------------------------------------------------
# /work/windoor-wizard-builder — the write-up, mirrored
# --------------------------------------------------------------------------------------
# The static mirror of Pages/WwbWriteup.razor. A case-study page is cv.json's record in
# the page's grammar; this route's booted page is prose written in the Razor file
# itself, so the same words are written here a second time, as for the style guide. A
# deliberate duplicate, for the visitor whose runtime never boots and for every reader
# that never runs it. Change both together: the doctest below fails when the two texts
# drift apart.
#
# It follows the booted page's text, headings, links and order, and none of its looks
# (WwbWriteup.razor.css is scoped and cannot reach a copy built here; the .prerendered
# rules style it instead).


def _text_words(markup: str) -> list[str]:
    """The words of a page's text once its markup is stripped: what a mirror and the
    Razor file it follows must share. Tags, Razor comments and aria-hidden spans drop
    out, entities are read, and punctuation goes.

    >>> _text_words('<p>It is <strong>wrong</strong>. <span aria-hidden="true">/</span> @* a note *@ Why?</p>')
    ['It', 'is', 'wrong', 'Why']
    """
    text = re.sub(r"@\*.*?\*@", "", markup, flags=re.S)
    text = re.sub(r'<span[^>]*aria-hidden="true"[^>]*>.*?</span>', "", text, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return "".join(char if char.isalnum() else " " for char in text).split()


def wwb_writeup_body() -> str:
    """WwbWriteup.razor's article as a plain document, part by part and in order.

    The h1 is the write-up's own, "Windoor Wizard Builder": it is what the booted page
    shows, where cv.json's title for the study is the long one. The code is
    preformatted text inside a scroll-x box (app.css), so its long lines scroll in the
    box instead of widening a narrow page. The figure's five boxes are a list and the
    Stack table a definition list of label and value, each in the booted page's reading
    order. The words are the Razor file's: the copy is changed together with it.

    >>> razor = (REPO_ROOT / "src/Cv.Web/Pages/WwbWriteup.razor").read_text(encoding="utf-8")
    >>> article = razor[razor.index("<article"):razor.index("</article>")]
    >>> _text_words(wwb_writeup_body()) == _text_words(article)
    True
    """
    code = e(
        "// There is deliberately NO decimal factory: a decimal entry point would invite\n"
        "// rounding (Math.Round(483.5) == 484), destroying the very half-millimetre\n"
        "// this type exists to preserve.\n"
        "public readonly record struct Millimetres\n"
        "{\n"
        "    public int Tenths { get; }\n"
        "\n"
        "    public static Millimetres FromTenths(int tenths) => new(tenths);\n"
        "    public static Millimetres FromMm(int wholeMm)   => new(wholeMm * 10);\n"
        "}"
    )
    points = _block(
        *(
            _block(f"<dt>{e(term)}</dt>", f"<dd>{definition}</dd>")
            for term, definition in (
                (
                    "The saw has width",
                    "Every cut consumes kerf. A packer that ignores it produces arrangements "
                    "that fit on paper and fail on the machine. Kerf is charged per placement, "
                    "not once per bar, because it is consumed per cut.",
                ),
                (
                    "It fails loudly",
                    "A piece longer than a usable bar can never be cut, however the rest are "
                    "arranged. Returning a best-effort arrangement would hand the shop floor a cut "
                    "list that cannot be executed, so the operation fails and names the offending "
                    "measurement.",
                ),
                (
                    "Packing is deterministic",
                    "The sort is stable, so ties keep their input order and two runs over the same "
                    "order produce identical cut lists. A cut list is printed, taken to the machine, "
                    "and cross-checked against the order. A packing that reshuffled between runs "
                    "would make that check meaningless.",
                ),
                (
                    "Nothing is hardcoded",
                    "Bar length, end trim, saw kerf, and the minimum reusable offcut all arrive from "
                    "the caller. A different workshop with a different saw is a configuration change.",
                ),
            )
        )
    )
    boxes = _items(
        [
            "WWB.Api",
            "WWB.Application\xa0·\xa0MediatR CQRS",
            "WWB.Domain",
            "WWB.Fabrication",
            "WWB.Infrastructure",
        ]
    )
    stack = _block(
        *(
            _block(f"<dt>{e(label)}</dt>", f"<dd>{value}</dd>")
            for label, value in (
                ("Backend", ".NET 10, Clean Architecture (Domain / Application / Infrastructure / Api)"),
                ("Application", "MediatR, CQRS"),
                ("Persistence", "EF Core, multi-tenant via <code>TenantId</code> global query filters"),
                ("Auth", "JWT"),
                ("Documents", "QuestPDF, Arabic right-to-left"),
                ("Frontend", "Angular 18: standalone components, OnPush, NgRx Signals, Arabic RTL"),
                ("Orchestration", ".NET Aspire (AppHost + ServiceDefaults)"),
            )
        )
    )

    return _block(
        '<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a>'
        '<span aria-hidden="true">/</span><a href="/#work">Selected work</a></nav>',
        "<h1>Windoor Wizard Builder</h1>",
        "<p>A personal project: SaaS for UPVC window and door workshops, with a cutting-optimization "
        "engine validated against real workshop orders.</p>",
        "<p>Egyptian UPVC window and door workshops run on WhatsApp, Excel, and paper. Quotes "
        "are priced by hand. Cut lists are worked out per job. The profile offcuts that "
        "decide whether a job is profitable are estimated.</p>",
        "<p>The domain is specific: a frame deduction registry, bar nesting, and the glass "
        "area and steel reinforcement that drive the real cost of a window. Without software "
        "that models them, the hard part is still done on paper.</p>",
        "<h2>How a length is stored</h2>",

        "<p>The shop cuts half-millimeters. In 195 verified rows from real orders, "
        "<strong>44 contained a half-millimeter cut</strong>: 483.5mm, not 483 and not 484. "
        "A cut list that rounds produces a window that does not fit, and the error is "
        "discovered after the profile has been cut.</p>",
        # What the booted page's code window carries in its bar: the namespace tag and
        # the file name.
        '<p class="mono">WWB.Fabrication · Millimetres.cs</p>',
        # The code scrolls inside its own box, so a narrow page never scrolls sideways.
        # The box is a focusable, named region: a keyboard reader must be able to reach
        # that scroll (axe-core: scrollable-region-focusable).
        f'<div class="scroll-x" role="region" aria-label="Millimetres.cs source code" tabindex="0">'
        f"<pre>{code}</pre></div>",
        "<p>Every length in the model either originates as whole millimeters (an opening "
        "measurement, a seed delta) or as the exact result of integer arithmetic on tenths. "
        "There is no legitimate path from a decimal into the model, and providing one would "
        "create an entry point through which rounding could reach the domain silently.</p>",
        "<p>The type has no constructor or factory for a decimal, so a rounded length "
        "cannot be created.</p>",
        "<h2>Bar nesting: bin packing, with a saw</h2>",
        "<p>A window frame is cut from stock bars of fixed length, and profile is the dominant "
        "material cost. Deciding how to lay pieces onto bars is one-dimensional bin packing, "
        "which is NP-hard, so the engine uses First-Fit-Decreasing: a well-understood "
        "heuristic with a known worst-case bound.</p>",
        f"<dl>\n{points}\n</dl>",
        "<h2>Merging two systems into one bounded context</h2>",
        "<p>The two halves were built separately and each lacked what the other had. The SaaS "
        "shell had authentication, multi-tenancy, quotes, orders, and Arabic RTL PDF output, "
        "but its pricing engine was <strong>hollow</strong>. The quote calculation was stubbed. "
        "The fabrication engine <em>was</em> that missing calculation, verified against real "
        "orders, but it had no tenancy and no persistence beyond JSON files.</p>",
        # The figure: five boxes, top to bottom and left to right as the booted page lays
        # them out, then its caption. The arrow between the rows is decoration.
        "<figure>\n"
        f"<ul>\n{boxes}\n</ul>\n"
        "<figcaption>tenant isolation via EF Core global query filters</figcaption>\n"
        "</figure>",
        "<p>The engine became a <strong>bounded context inside the SaaS</strong>. The fabrication "
        "calculations always run in the context of a quote belonging to a tenant, they share that "
        "transaction, and they have no independent lifecycle.</p>",
        "<p>Multi-tenancy is enforced through EF Core global query filters on "
        "<code>TenantId</code>. EF Core applies the filter itself, so no query depends on "
        "somebody remembering the tenant. A convention of hand-written <code>WHERE</code> "
        "clauses fails the first time somebody forgets. The system holds one workshop's pricing "
        "against its competitors', so tenant isolation is a security property.</p>",
        "<h2>Checked against real orders</h2>",
        "<p>Its output is <strong>checked against real orders</strong> from a working "
        "workshop. The merged solution carries <strong>491 passing unit tests</strong>.</p>",
        "<p>Alongside those, 72 tests are held deliberately red as the integration specification. "
        "After restructuring, those 72 failed, all of them value assertions against the SaaS's "
        "stubbed pricing service. None were &quot;type not found&quot; errors, which is what a bad "
        "copy of the engine would produce. The failures were pre-existing and <em>diagnostic</em>, "
        "specifying exactly which multipliers the real engine must satisfy once wired in. They were "
        "kept failing and documented as the acceptance criteria for integration.</p>",
        "<h2>Stack</h2>",
        f"<dl>\n{stack}\n</dl>",

        '<p><a href="/#work">← Back to selected work</a></p>',
    )


# --------------------------------------------------------------------------------------
# Structured data
# --------------------------------------------------------------------------------------


def person_schema(cv: dict, base_url: str) -> dict:
    """The block that lets a search engine — and an LLM — answer "who is this person".

    Search engines have read this for years. It now also feeds the assistants people ask
    instead of searching, which is the single highest-return item on a personal site.
    """
    profile = cv["profile"]

    same_as = [url for url in (profile.get("linkedIn"), profile.get("gitHub")) if url]

    knows_about = [skill for group in cv.get("skillGroups", []) for skill in group["skills"]]

    # One entry per institution, in first-mention order: two diplomas from one academy
    # are one place the person studied at, not two.
    alumni = [
        {"@type": "EducationalOrganization", "name": institution}
        for institution in dict.fromkeys(
            entry["institution"] for entry in cv.get("education", [])
        )
    ]

    current = next(
        (entry for entry in cv.get("experience", []) if not entry["period"].get("end")),
        None,
    )

    schema = {
        "@type": "Person",
        "@id": f"{base_url}/#person",
        "name": profile["name"],
        "jobTitle": profile["title"],
        "description": cv["summary"],
        "email": f"mailto:{profile['email']}",
        "url": base_url + "/",
        "image": f"{base_url}/og-preview.png",
        "address": {"@type": "PostalAddress", "addressLocality": profile["location"]},
        "sameAs": same_as,
        # Deduplicated with order preserved: dict.fromkeys is the idiom for that.
        "knowsAbout": list(dict.fromkeys(knows_about)),
        "alumniOf": alumni,
        # schema.org wants the language, not the proficiency: "Arabic", not
        # "Arabic — native". The proficiency stays on the page and in llms.txt.
        "knowsLanguage": [
            language.split("—")[0].strip() for language in profile.get("languages", [])
        ],
        "award": [award["title"] for award in cv.get("awards", [])],
    }

    if current:
        schema["worksFor"] = {"@type": "Organization", "name": current["company"]}

    return schema


def breadcrumbs(base_url: str, trail: list[tuple[str, str]]) -> dict:
    def item(path: str) -> str:
        # A fragment is an anchor on the home page, so its address is the home address
        # plus the fragment. Without this rule "Selected work" (#work) came out as the
        # bare home address, the same item "Home" is.
        if path.startswith("#"):
            return f"{base_url}/{path}"

        return route_address(base_url, path)

    return {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": index,
                "name": name,
                "item": item(path),
            }
            for index, (name, path) in enumerate(trail, start=1)
        ],
    }


# --------------------------------------------------------------------------------------
# Route table — the single source for prerendering, the sitemap and llms.txt
# --------------------------------------------------------------------------------------

# Search results cut a title at roughly sixty characters; verify_routes_are_distinct
# fails any route title past this limit.
TITLE_MAX_CHARS = 70
TITLE_SEPARATOR = " - "

# A meta description is read in about this many characters before the interface cuts it.
DESCRIPTION_MAX_CHARS = 160

# A sentence ends at a period, a question mark or an exclamation mark that is followed by
# the end of the text or by a space and an uppercase letter.
_SENTENCE_END_RE = re.compile(r"[.?!](?=\s+[A-Z]|\s*$)")


def split_sentences(summary: str) -> list[str]:
    """Split prose into sentences. A period inside a name does not end one.

    >>> split_sentences("Re-architected a Temporal.io orchestrator. Cut the cycle to 3 days.")
    ['Re-architected a Temporal.io orchestrator.', 'Cut the cycle to 3 days.']

    >>> split_sentences("Shipped it.")
    ['Shipped it.']
    """
    sentences: list[str] = []
    start = 0
    for end in _SENTENCE_END_RE.finditer(summary):
        sentence = summary[start:end.end()].strip()
        if sentence:
            sentences.append(sentence)
        start = end.end()

    tail = summary[start:].strip()
    if tail:
        sentences.append(tail)

    return sentences


def leading_sentences(summary: str, limit: int = DESCRIPTION_MAX_CHARS) -> str:
    """Whole sentences from the start of the summary, up to `limit` characters.

    A description is cut by the reader's interface, never by the writer: sentences are
    added while they fit, and at least one is kept however long it is.

    >>> leading_sentences("First one. Second, longer. Third.", 26)
    'First one. Second, longer.'
    """
    sentences = split_sentences(summary)
    description = sentences[0] if sentences else ""
    for sentence in sentences[1:]:
        if len(description) + 1 + len(sentence) > limit:
            break
        description = f"{description} {sentence}"

    return description


def home_title(name: str, profile_title: str) -> str:
    """The home page's title, by the rule Home.razor applies after boot.

    The profile title's dash becomes a middle dot, because the dash is the separator
    between the name and the title. While the string runs past the limit its last
    segment goes, first at " & ", then at the dot. Both files hold this one rule so the
    saved page and the booted page show the same string in the tab.

    >>> home_title("Bahaa Aldeen Mohamed", "Senior .NET Engineer — Legacy Modernization & Backend Systems")
    'Bahaa Aldeen Mohamed - Senior .NET Engineer · Legacy Modernization'
    """
    title = f"{name}{TITLE_SEPARATOR}{profile_title.replace('—', '·')}"
    while len(title) > TITLE_MAX_CHARS:
        cut = max(title.rfind(" & "), title.rfind(" · "))
        if cut < 0:
            break
        title = title[:cut]

    return title


def build_routes(
    cv: dict,
    base_url: str,
    testimonials: list[dict] | None = None,
) -> list[Route]:
    profile = cv["profile"]
    name = profile["name"]

    routes = [
        Route(
            path="",
            title=home_title(name, profile["title"]),
            description=leading_sentences(cv["summary"]),
            og_type="profile",
            # The hero and marquee are full-bleed; they ride ahead of the measured
            # document so the static first viewport matches the booted one.
            pre_body=home_pre_body(cv),
            body=home_body(cv, testimonials),
            json_ld=[
                person_schema(cv, base_url),
                {
                    "@type": "ProfilePage",
                    "@id": f"{base_url}/#profilepage",
                    "name": f"{name} — portfolio",
                    "mainEntity": {"@id": f"{base_url}/#person"},
                },
            ],
        ),
        Route(
            path="cv",
            title=f"{name} - CV",
            description=(
                f"The printable, ATS-readable CV for {name}: {profile['title']}. "
                "Experience, skills, education, certifications and awards."
            ),
            # PrintCv.razor's own order: the action row, then the document.
            pre_body=cv_action_row(),
            body=cv_body(cv),
            json_ld=[breadcrumbs(base_url, [("Home", ""), ("CV", "cv")])],
            site_chrome=False,
        ),
    ]

    # Every case study has a page. Derived from cv.json rather than listed by hand, so
    # adding one adds its route, its sitemap entry and its llms.txt line in a single edit.
    #
    # Where a hand-written long-form write-up exists, its URL is the canonical page for
    # that work and the generated /work/{slug} route is not emitted separately — the app
    # routes the same path to the write-up component, because Blazor matches a literal
    # segment ahead of a parameter. Two URLs for one piece of work would split its
    # ranking and give a reader a choice with no right answer.
    for study in sorted(cv.get("caseStudies", []), key=lambda s: s.get("displayOrder", 0)):
        path = (study.get("writeupUrl") or f"/work/{study['slug']}").strip("/")

        # Case study titles are written as full sentences for the page heading, which is
        # too long for a <title>: a search result truncates at roughly sixty characters,
        # and the name is the part that must survive. shortTitle is the written-down
        # version of that, rather than a truncation that reads like a mistake.
        short_title = study.get("shortTitle") or study["title"]

        # The page the app serves at this address. Where the study has a write-up, it
        # is the write-up page (WwbWriteup.razor) and not CaseStudyPage.razor, so the
        # saved page follows that one, and the h1 on it is the short title: the
        # JSON-LD headline names what the page itself shows.
        has_writeup = bool((study.get("writeupUrl") or "").strip())

        route = Route(
            path=path,
            title=f"{short_title} - {name}",
            description=study.get("summary", "")[:300],
            body=wwb_writeup_body() if has_writeup else case_study_body(cv, study),
            # The JSON-LD below calls the page a TechArticle; the Open Graph type agrees.
            og_type="article",
        )
        route.json_ld = [
            breadcrumbs(
                base_url,
                [("Home", ""), ("Selected work", "#work"), (study["title"], path)],
            ),
            {
                "@type": "TechArticle",
                "headline": short_title if has_writeup else study["title"],
                "description": study.get("summary", ""),
                "author": {"@id": f"{base_url}/#person"},
                # The article is about work; this says which page holds it.
                "mainEntityOfPage": {"@type": "WebPage", "@id": route.url.format(base=base_url)},
            },
        ]
        routes.append(route)

    # One page for every recommendation. Derived from the data file like the case
    # studies, so publishing a testimonial publishes its place here with no new code.
    # While the file is empty the page still exists (a stale link must not 404) but is
    # noindex and left out of sitemap.xml and llms.txt: absence is neutral, an
    # advertised "no recommendations yet" is not.
    entries = sorted(testimonials or [], key=lambda t: t.get("displayOrder", 0))
    routes.append(
        Route(
            path="testimonials",
            title=f"Testimonials - {name}",
            description=(
                f"Recommendations for {name} from colleagues and collaborators, "
                "each attributed to the person who wrote it."
            ),
            body=testimonials_body(entries, cv),
            json_ld=[breadcrumbs(base_url, [("Home", ""), ("Testimonials", "testimonials")])],
            indexable=bool(entries),
        )
    )

    # The live style guide. noindex on purpose: it is a working reference for
    # building the site (linked from the footer), not a route a recruiter or a
    # crawler needs — so it stays out of sitemap.xml and llms.txt while remaining
    # directly reachable. The body rides in pre_body like the home hero: kit
    # markup needs the full ruled column, not the measured .prerendered document
    # styles (the empty .prerendered div still hides the loading spinner).
    routes.append(
        Route(
            path="styleguide",
            title=f"Style guide · {name}",
            description=(
                "The design tokens and components this site is built from, "
                "shown live with this site's own content."
            ),
            pre_body=styleguide_body(cv),
            indexable=False,
        )
    )

    routes.append(
        Route(
            path="404",
            title=f"Page not found - {name}",
            description="That page does not exist on this site.",
            # The router console mirrors NotFound.razor with one difference: at
            # prerender time there is no requested path to show, so the open line
            # says in plain words what the router was asked for. Change both together.
            body=(
                "<h1>Page not found</h1>"
                "<p>Nothing lives at this address. Try the "
                '<a href="/">home page</a> or the <a href="/cv">CV</a>.</p>'
                '<div class="hl-window notfound__window">'
                '<div class="hl-window__bar">'
                '<div class="hl-window__dots"><i></i><i></i><i></i></div>'
                '<span class="hl-window__title">router</span></div>'
                '<div class="hl-window__log notfound__log">'
                '<p class="hl-window__line hl-window__line--cmd">open the page you asked for</p>'
                '<p class="hl-window__line notfound__warn">route not found</p>'
                '<p class="hl-window__line hl-window__line--accent">◆ try one of these</p>'
                '<p class="hl-window__line notfound__route"><a href="/">/</a></p>'
                '<p class="hl-window__line notfound__route"><a href="/#work">/#work</a></p>'
                '<p class="hl-window__line notfound__route"><a href="/cv">/cv</a></p>'
                "</div></div>"
            ),
            indexable=False,
        )
    )

    return routes


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------

# The shell's own tags, which every route replaces with its own.
TITLE_RE = re.compile(r"<title>.*?</title>", re.DOTALL)
DESCRIPTION_RE = re.compile(r'<meta\s+name="description"[^>]*>')
OG_TYPE_RE = re.compile(r'<meta\s+property="og:type"[^>]*>')
OG_TITLE_RE = re.compile(r'<meta\s+property="og:title"[^>]*>')
OG_DESCRIPTION_RE = re.compile(r'<meta\s+property="og:description"[^>]*>')
OG_URL_RE = re.compile(r'<meta\s+property="og:url"[^>]*>')
OG_IMAGE_ALT_RE = re.compile(r'<meta\s+property="og:image:alt"[^>]*>')
TWITTER_TITLE_RE = re.compile(r'<meta\s+name="twitter:title"[^>]*>')
TWITTER_DESCRIPTION_RE = re.compile(r'<meta\s+name="twitter:description"[^>]*>')
TWITTER_IMAGE_ALT_RE = re.compile(r'<meta\s+name="twitter:image:alt"[^>]*>')
# The og:url line whole, indentation and line break included: the 404 page drops the tag
# rather than leaving an empty line where it stood.
OG_URL_LINE_RE = re.compile(r'[ \t]*<meta\s+property="og:url"[^>]*>[ \t]*\n')
# The shell's #app contains the loading spinner and a loading-text div before its own
# closing tag. A non-greedy `.*?</div>` here would stop at the loading-text div's
# closing tag instead of #app's, nesting the prerendered content INSIDE the loading
# indicator — which `#app:has(.prerendered) .loading-progress-text { display: none }`
# then hides. Every route would ship its content pre-hidden: a blank page until
# WebAssembly boots, which is precisely the blank second this script exists to remove
# and precisely the invisible-content class of bug this repository keeps a rule about.
# So the match runs to #app's own closing tag, and render() re-checks the result.
APP_DIV_RE = re.compile(
    r'(<div id="app">)(.*?<div class="loading-progress-text"></div>)(\s*</div>)',
    re.DOTALL,
)

# The nesting defect the regex above once produced, detectable in the output text:
# the prerendered block as the first thing inside the loading-text div.
BAD_NESTING_RE = re.compile(
    r'<div class="loading-progress-text">[^<]*<div class="prerendered"'
)


# Assets referenced from index.html by bare path. The framework's own script already
# carries a fingerprint; nothing else did, which is the bug this fixes.
VERSIONED_ASSETS = [
    "kit/hairline.css",
    "kit/hairline.js",
    "css/app.css",
    "css/print.css",
    "Cv.Web.styles.css",
    "favicon.png",
    "apple-touch-icon.png",
    "manifest.webmanifest",
    "js/boot.js",
    "service-worker.js",
]


# The nav, as markup, exactly as MainLayout.razor renders it. The prerendered shell
# must carry this header because booting the runtime is deferred (wwwroot/js/boot.js):
# until WebAssembly arrives — possibly never, on a data-saver connection — these links
# and the theme button are the only site chrome a reader has.
#
# This is the one deliberate duplication between C# and this script. When the layout's
# nav, theme button or footer changes, change them here too; both sides carry comments
# pointing at the other. The classes (site-header, site-nav, theme-toggle) are styled by
# app.css and the kit's .hl-* classes by hairline.css, both inlined into the same pages,
# so the chrome looks identical before and after boot — and Blazor replaces the whole
# block when it takes over.
#
# Each label names the heading its section shows, as far as one short word can:
# "Experience" is the timeline's own heading. "Credentials" stays for the section headed
# "Recognition, education, and certifications", which has no one word of its own and
# whose anchor is #credentials.
NAV_LINKS = (
    ("/#work", "Work"),
    ("/#skills", "Skills"),
    ("/#timeline", "Experience"),
    ("/#credentials", "Credentials"),
    ("/testimonials", "Testimonials"),
    ("/cv", "CV"),
)

# The nav renders the same link MainLayout.razor renders: only while a quote exists.
# A screening recruiter's one speculative click must not land on an empty page.
NAV_LINKS_WITHOUT_TESTIMONIALS = tuple(
    link for link in NAV_LINKS if link[0] != "/testimonials"
)


def static_main_href(path: str) -> str:
    """The in-page address of a route's own main element: MainLayout.razor's MainHref.

    Under <base href="/" /> a bare "#main" resolves to the home page, so from any other
    route the skip link and "Back to top" opened the home page instead of staying where
    they are. The root is "/", the 404 page is the file 404.html, and every other route
    is served at its slashed address.

    >>> static_main_href("")
    '/#main'
    >>> static_main_href("work/legacy-modernization")
    '/work/legacy-modernization/#main'
    >>> static_main_href("404")
    '/404.html#main'
    """
    page = "/404.html" if path == "404" else (f"/{path}/" if path else "/")
    return f"{page}#main"


def static_shell_header(cv: dict, path: str, include_testimonials: bool) -> str:
    """
    The pre-boot chrome, duplicated from MainLayout.razor (see the note above):
    the skip link, then the kit's fixed .hl-header bar with the wordmark (name +
    short title), nav, theme switch and the CV pill inside .hl-container.

    The theme control is the same switch: tap toggles (delegated click in the shell's
    inline script), drag is added by that script after first paint. aria-checked is
    painted by paintStaticThemeButtons in index.html; the knob's side and icon are
    pure CSS state in app.css, so this markup and the Blazor render stay identical on
    the one control that switches the whole palette.

    Two things follow the layout's own order and names. The nav comes before the
    switch, as it does in MainLayout.razor: that is the reading and Tab order on wide
    screens, where app.css draws the switch last. And the nav carries aria-label
    "Main", because the page holds other navigation elements (Footer, Contact, the
    crumbs) and an unnamed one beside them says nothing about which list it is.

    The skip link lands on this route's own main element, the id render() gives it. Its
    href is built from the route's path (static_main_href): without script it is a plain
    link to that element on the same page. After boot MainLayout.razor's own skip link
    takes over, and it is the one that moves focus to main.
    """
    links = NAV_LINKS if include_testimonials else NAV_LINKS_WITHOUT_TESTIMONIALS
    # The CV item is the bar's one primary pill; every other item is a plain link.
    nav = "".join(
        f'<a class="hl-btn hl-btn--primary hl-btn--sm site-nav__cta" href="{href}">{e(label)}</a>'
        if href == "/cv"
        else f'<a href="{href}">{e(label)}</a>'
        for href, label in links
    )
    # The wordmark's quiet companion: the discipline half of the title, before the
    # em dash — the same split MainLayout.razor's ShortTitle makes.
    title = cv["profile"]["title"]
    short_title = title.split("—")[0].strip() if title else ""
    return (
        f'<a class="skip-link" href="{e(static_main_href(path))}">Skip to content</a>'
        '<header class="site-header hl-header">'
        '<div class="hl-container header-capsule">'
        f'<a class="site-header__name" href="/">{e(cv["profile"]["name"])}'
        f'<span class="site-header__title">{e(short_title)}</span></a>'
        f'<nav class="site-nav" aria-label="Main">{nav}</nav>'
        '<button type="button" class="theme-toggle" role="switch" aria-checked="false" '
        'data-static-theme-toggle aria-label="Switch theme" title="Switch theme">'
        '<span class="theme-toggle__track" aria-hidden="true">'
        '<span class="theme-toggle__knob">'
        '<svg class="icon-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.6" stroke-linecap="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="4"></circle>'
        '<path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2'
        'M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"></path></svg>'
        '<svg class="icon-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"></path></svg>'
        "</span></span></button>"
        "</div></header>"
    )


def static_shell_footer(cv: dict, path: str) -> str:
    """
    The pre-boot footer, duplicated from MainLayout.razor (see the note above): who and
    where in one cell, the closing links in another, on the kit's ruled grid.

    The links are the ones a reader finishes with, the GitHub and LinkedIn profiles
    among them, so they are on every saved page and not only after boot. "Back to top"
    shares the skip link's address (static_main_href): a plain fragment link without
    script. MainLayout.razor takes the click over and focuses main; before that this
    link does what any fragment link does. No script otherwise: the kit's classes and
    app.css carry the look, and Blazor replaces the whole block on boot.
    """
    profile = cv["profile"]
    links = [
        f'<a class="site-footer__email" href="mailto:{e(profile["email"])}">{e(profile["email"])}</a>'
    ]
    for key, label in (("gitHub", "GitHub"), ("linkedIn", "LinkedIn")):
        address = (profile.get(key) or "").strip()
        if address:
            links.append(f'<a href="{e(address)}">{label}</a>')
    links.append('<a href="/cv">CV</a>')
    links.append('<a href="/styleguide">Style guide</a>')
    links.append(f'<a href="{e(static_main_href(path))}">Back to top</a>')

    return (
        '<footer class="site-footer"><div class="hl-container">'
        '<div class="hl-grid site-footer__grid">'
        '<p class="hl-cell site-footer__who">'
        f'<span class="site-footer__name">{e(profile["name"])}</span>'
        f'<span class="site-footer__title">{e(profile["title"])}</span>'
        f'<span class="site-footer__loc">{e(profile["location"])}</span>'
        "</p>"
        # A line break between the links: textContent runs them together otherwise.
        f'<nav class="hl-cell site-footer__links" aria-label="Footer">'
        f"{_block(*links)}"
        "</nav>"
        "</div></div></footer>"
    )


def static_contact_dock(cv: dict) -> str:
    """
    The pre-boot contact dock, duplicated from MainLayout.razor (see its comment):
    the kit's .hl-dock — a full-width fixed bar at the viewport's foot, ghost pills
    for the channels and the CV as the one primary pill. No script, so it works for
    every visitor the WebAssembly runtime never reaches. The tel: href carries the
    digits (Profile.PhoneHref's C# equivalent: keep the leading +, drop everything
    else) without printing the number as text anywhere.
    """
    phone = cv["profile"]["phone"]
    tel = "".join(c for c in phone if c.isdigit() or c == "+")
    # Profile.WhatsAppHref's equivalent: wa.me wants bare digits, no "+".
    whatsapp = "https://wa.me/" + "".join(c for c in phone if c.isdigit())
    mail = e(cv["profile"]["email"])
    return (
        '<nav class="contact-dock hl-dock" aria-label="Contact">'
        f'<a class="contact-dock__action" href="tel:{tel}">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 '
        '19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 '
        '2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 '
        '2.81.7A2 2 0 0 1 22 16.92z"></path></svg>'
        "<span>Call</span></a>"
        f'<a class="contact-dock__action" href="{whatsapp}" target="_blank" rel="noopener">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"></path>'
        '</svg>'
        "<span>WhatsApp</span></a>"
        f'<a class="contact-dock__action" href="mailto:{mail}">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<rect x="2" y="4" width="20" height="16" rx="2"></rect>'
        '<path d="m22 6-10 7L2 6"></path></svg>'
        "<span>Email</span></a>"
        f'<a class="contact-dock__action contact-dock__action--cv" href="/{CV_PDF_NAME}" '
        'target="_blank" rel="noopener" download>'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M12 3v12m-5-5 5 5 5-5M5 21h14"></path></svg>'
        "<span>CV</span></a></nav>"
    )


def asset_versions(publish: Path) -> dict[str, str]:
    """Map each versionable asset to a short hash of its own contents.

    Hashing the content rather than stamping the build is the point: an asset that did
    not change keeps its URL and stays cached, so a deploy only invalidates what it
    actually touched.
    """
    versions: dict[str, str] = {}

    for asset in VERSIONED_ASSETS:
        path = publish / asset
        if path.exists():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
            versions[asset] = digest

    return versions


def write_manifest_description(path: Path, description: str) -> None:
    """Put the summary's first sentence into the published manifest.

    The source manifest (wwwroot/manifest.webmanifest) carries the same sentence by hand,
    for `dotnet run` alone. A published build derives it from cv.json instead, so the two
    cannot drift past each other. The file goes back in the source's own layout (two-space
    indent, one closing newline, the line endings it came with), so a build whose summary
    did not change rewrites it byte for byte.
    """
    if not path.exists() or not description:
        return

    raw = path.read_bytes()
    manifest = json.loads(raw.decode("utf-8"))
    manifest["description"] = description
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if b"\r\n" in raw:
        text = text.replace("\n", "\r\n")
    path.write_bytes(text.encode("utf-8"))


# The compressed twins `dotnet publish` writes beside three files this script rewrites.
# They keep the shell from before prerendering and the worker and manifest from before
# their stamping, so a host that served one would hand out the stale copy. GitHub Pages
# ignores them and compresses on its own; nothing on the site asks for them.
STALE_SIDECARS = (
    "index.html.gz",
    "index.html.br",
    "service-worker.js.gz",
    "service-worker.js.br",
    "manifest.webmanifest.gz",
    "manifest.webmanifest.br",
)


# The two heaviest files in the boot payload, by far: the WebAssembly runtime and the
# base class library. Together they are most of what a cold visit downloads. The Blazor
# loader only requests them after it has been discovered, fetched, parsed and run —
# measured at well over a second after navigation on the published site — and every
# millisecond before that is a millisecond the connection sits idle. Preloading them
# from the document starts the transfer as soon as the HTML is parsed.
BOOT_PRELOAD_PREFIXES = ("dotnet.native.", "System.Private.CoreLib.")


def boot_preloads(publish: Path) -> list[str]:
    """Fingerprinted URLs of the heaviest framework files, for <link rel=preload>."""
    framework = publish / "_framework"
    if not framework.is_dir():
        return []

    preloads = []

    for prefix in BOOT_PRELOAD_PREFIXES:
        matches = sorted(framework.glob(f"{prefix}*.wasm"))
        if matches:
            # `crossorigin` must match how the loader fetches (CORS mode), or the
            # preload is not reused and the file downloads twice.
            name = matches[0].name
            preloads.append(f'<link rel="preload" href="_framework/{name}" as="fetch" crossorigin />')

    return preloads


def version_asset_urls(page: str, versions: dict[str, str]) -> str:
    """Append ?v=<hash> to every versioned asset reference in the page.

    Without this a returning browser runs new HTML and new WebAssembly against a cached
    stylesheet and a cached cv.json — which is not a cosmetic problem on a document whose
    entire purpose is being current. It showed up as a theme button rendering unstyled
    and a footer displaying a job title that had been replaced.
    """
    for asset, digest in versions.items():
        # Match the asset only as a complete href/src value, so "css/app.css" cannot also
        # rewrite a longer path that happens to start with it.
        page = re.sub(
            rf'((?:href|src)=")({re.escape(asset)})(")',
            rf"\g<1>\g<2>?v={digest}\g<3>",
            page,
        )

    return page


# --------------------------------------------------------------------------------------
# First-paint CSS
#
# The site's own bar is that content is visible in under a second on a cold visit. A
# render-blocking stylesheet is the last thing standing between the HTML arriving and
# the first pixel, because the browser paints nothing until CSS it has been told is
# render-blocking has been fetched — one more same-origin round trip on a fast
# connection, several hundred milliseconds on a bad one.
#
# The split below follows what each stylesheet is actually needed for:
#
#   * app.css styles the prerendered content inside #app, the loading indicator and
#     the long-form layout — everything a person sees before WebAssembly boots. It is
#     inlined into every page, so first paint needs no round trip at all. Gzip merges
#     most of the cost: the bytes were being downloaded anyway, just as a second file.
#   * Cv.Web.styles.css is Blazor's CSS-isolation bundle — component-owned looks that
#     cannot apply until components exist, i.e. until the runtime has booted, seconds
#     after first paint. It loads asynchronously (the same media="print" swap used for
#     the Google Fonts stylesheet) instead of being inlined, which would have made
#     every page carry its ~15 KB gz for nothing a first-paint reader sees.
#   * print.css is only consulted when printing, so it is marked media="print" and
#     never blocks a screen render.
#
# All three are derived from the published output at build time, so they cannot drift
# from what the app itself loads.
# --------------------------------------------------------------------------------------

CRITICAL_CSS_LINK_RE = re.compile(r'<link rel="stylesheet" href="css/app\.css[^"]*" />')
KIT_CSS_LINK_RE = re.compile(r'<link rel="stylesheet" href="kit/hairline\.css[^"]*" />')
PRINT_CSS_LINK_RE = re.compile(r'<link rel="stylesheet" href="(css/print\.css[^"]*)" />')
COMPONENT_CSS_LINK_RE = re.compile(r'<link href="(Cv\.Web\.styles\.css[^"]*)" rel="stylesheet" />')


def inline_first_paint_css(page: str, app_css: str, kit_css: str = "") -> str:
    """Apply the three-way stylesheet split to one rendered page."""
    # A "</style" inside the CSS would terminate the inline block early and mangle the
    # page. Verified absent today; this makes the failure loud if that ever changes.
    if "</" in kit_css:
        raise SystemExit("prerender: kit/hairline.css contains '</'; it cannot be inlined safely.")
    if "</" in app_css:
        raise SystemExit("prerender: app.css contains '</'; it cannot be inlined safely.")

    # The kit is inlined first: its :root tokens must be parsed before app.css's
    # aliases read them, exactly like the link order in the shell.
    page, count = KIT_CSS_LINK_RE.subn(
        lambda _: f"<style>\n{kit_css}</style>", page, count=1
    )
    if count == 0:
        raise SystemExit('prerender: could not find the kit/hairline.css link to inline.')

    page, count = CRITICAL_CSS_LINK_RE.subn(
        lambda _: f"<style>\n{app_css}</style>", page, count=1
    )
    if count == 0:
        raise SystemExit('prerender: could not find the css/app.css link to inline.')

    page, count = PRINT_CSS_LINK_RE.subn(
        lambda m: f'<link rel="stylesheet" href="{m.group(1)}" media="print" />', page, count=1
    )
    if count == 0:
        raise SystemExit('prerender: could not find the css/print.css link to defer.')

    def defer_component_css(match: re.Match[str]) -> str:
        href = match.group(1)
        return (
            f'<link rel="preload" href="{href}" as="style" />\n'
            f'    <link rel="stylesheet" href="{href}" media="print" onload="this.media=\'all\'" />\n'
            f'    <noscript><link rel="stylesheet" href="{href}" /></noscript>'
        )

    page, count = COMPONENT_CSS_LINK_RE.subn(defer_component_css, page, count=1)
    if count == 0:
        raise SystemExit('prerender: could not find the Cv.Web.styles.css link to defer.')

    return page


def render(
    route: Route,
    shell: str,
    base_url: str,
    versions: dict[str, str] | None = None,
    preloads: list[str] | None = None,
    app_css: str = "",
    shell_header: str = "",
    contact_dock: str = "",
    sw_registration: str = "",
    kit_css: str = "",
    shell_footer: str = "",
) -> str:
    url = route.url.format(base=base_url)
    page = version_asset_urls(shell, versions or {})
    page = inline_first_paint_css(page, app_css, kit_css)

    page = TITLE_RE.sub(lambda _: f"<title>{e(route.title)}</title>", page, count=1)
    page = DESCRIPTION_RE.sub(
        lambda _: f'<meta name="description" content="{e(route.description)}" />', page, count=1
    )
    page = OG_TITLE_RE.sub(
        lambda _: f'<meta property="og:title" content="{e(route.title)}" />', page, count=1
    )
    page = OG_DESCRIPTION_RE.sub(
        lambda _: f'<meta property="og:description" content="{e(route.description)}" />',
        page,
        count=1,
    )
    page = OG_TYPE_RE.sub(
        lambda _: f'<meta property="og:type" content="{e(route.og_type)}" />', page, count=1
    )

    # GitHub Pages answers every unknown address with the 404 page, so none of them is
    # its own: a canonical or an og:url there would name /404 as the page for all of them.
    not_found = route.path == "404"
    if not_found:
        page = OG_URL_LINE_RE.sub("", page, count=1)
    else:
        page = OG_URL_RE.sub(
            lambda _: f'<meta property="og:url" content="{e(url)}" />', page, count=1
        )

    # One preview image serves the whole site. What it shows is the page, so its alt text
    # is the route's title, the string og:title carries; X reads the same text for its card.
    page = OG_IMAGE_ALT_RE.sub(
        lambda _: f'<meta property="og:image:alt" content="{e(route.title)}" />', page, count=1
    )
    page = TWITTER_TITLE_RE.sub(
        lambda _: f'<meta name="twitter:title" content="{e(route.title)}" />', page, count=1
    )
    page = TWITTER_DESCRIPTION_RE.sub(
        lambda _: f'<meta name="twitter:description" content="{e(route.description)}" />',
        page,
        count=1,
    )
    page = TWITTER_IMAGE_ALT_RE.sub(
        lambda _: f'<meta name="twitter:image:alt" content="{e(route.title)}" />', page, count=1
    )

    # A copy per route: the same preloads list is passed in for every one of them.
    head_additions = list(preloads or [])
    if not not_found:
        head_additions.append(f'<link rel="canonical" href="{e(url)}" />')

    if not route.indexable:
        head_additions.append('<meta name="robots" content="noindex" />')

    # Cloudflare Web Analytics: cookieless, so no consent banner is required.
    #
    # The token is not a credential — Cloudflare serves it in the page source of every
    # site that uses it — so it lives in the workflow rather than in a secret. It is read
    # from the environment anyway so that CI builds, which set nothing, never report
    # traffic from a test run as if it were a real visit.
    #
    # The tag matches the snippet Cloudflare issues, type="module" included.
    if token := os.environ.get("CF_ANALYTICS_TOKEN", "").strip():
        head_additions.append(
            "<!-- Cloudflare Web Analytics -->"
            '<script type="module" src="https://static.cloudflareinsights.com/beacon.min.js" '
            f"data-cf-beacon='{{\"token\": \"{e(token)}\"}}'></script>"
        )

    if route.json_ld:
        graph = {"@context": "https://schema.org", "@graph": route.json_ld}
        # No HTML escaping inside a script block; guard only the sequence that could
        # close it early.
        payload = json.dumps(graph, ensure_ascii=False, indent=2).replace("</", "<\\/")
        head_additions.append(f'<script type="application/ld+json">{payload}</script>')

    page = page.replace("</head>", "    " + "\n    ".join(head_additions) + "\n</head>", 1)

    # Blazor clears #app on boot, so this content is what a non-executing crawler reads
    # and what a person sees before the runtime arrives. The loading indicator already
    # in the shell is kept ahead of it. Everything sits in a <main id="main"> — the
    # same element MainLayout.razor renders — so the fixed-header offset in app.css
    # applies to the static copy exactly as it does after boot; the home route's
    # full-bleed hero (pre_body) rides ahead of the measured .prerendered document.
    if route.body or route.pre_body:
        # The main element as the page's own layout renders it, tabindex included: it
        # is the skip link's target here, and FocusOnNavigate's (App.razor) once Blazor
        # is up. The CV page has no header, and .cv-main lifts the header's clearance.
        main_class = "" if route.site_chrome else ' class="cv-main"'
        # The CV's wrapper carries a second class, for app.css to tell that copy apart
        # from the measured document every other route gets. Both classes are needed:
        # boot.js holds a saved page on screen only while it finds a .prerendered block,
        # so a wrapper named prerendered--cv alone would drop /cv into the loading
        # placeholder at boot.
        wrapper = "prerendered" if route.site_chrome else "prerendered prerendered--cv"

        def replace_app(match: re.Match[str]) -> str:
            return (
                f"{match.group(1)}{match.group(2)}"
                f"{shell_header}"
                f'\n<main id="main"{main_class} tabindex="-1">{route.pre_body}'
                # id="main" is the skip link's target: the static shell carries the
                # same link MainLayout.razor does, and this block is its destination
                # until Blazor's own <main id="main"> replaces everything here.
                f'<div class="{wrapper}">{route.body}</div></main>'
                # MainLayout.razor's order: main, the footer, the dock.
                f"{shell_footer}"
                # The dock is position:fixed, so its DOM home is arbitrary; it rides
                # inside #app because Blazor replaces that block wholesale on boot.
                f"{contact_dock}"
                f"{match.group(3)}"
            )

        page, count = APP_DIV_RE.subn(replace_app, page, count=1)
        if count == 0:
            raise SystemExit('prerender: could not find <div id="app"> in the shell.')
        if BAD_NESTING_RE.search(page):
            raise SystemExit(
                "prerender: the prerendered block was nested inside the loading "
                "indicator, which CSS then hides. The #app regex and the shell have "
                "drifted apart; real readers would see a blank page until boot."
            )

    if sw_registration:
        page = page.replace("</body>", f"{sw_registration}</body>", 1)

    return page


def write_sitemap(routes: list[Route], base_url: str, out: Path) -> None:
    today = date.today().isoformat()
    entries = "\n".join(
        f"  <url><loc>{e(route.url.format(base=base_url))}</loc>"
        f"<lastmod>{today}</lastmod></url>"
        for route in routes
        if route.indexable
    )
    out.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}\n"
        "</urlset>\n",
        encoding="utf-8",
    )


def write_robots(base_url: str, out: Path) -> None:
    out.write_text(
        "# Everything here is meant to be found — it is a CV.\n"
        "User-agent: *\n"
        "Allow: /\n"
        "\n"
        f"Sitemap: {base_url}/sitemap.xml\n",
        encoding="utf-8",
    )


def write_llms_txt(cv: dict, routes: list[Route], base_url: str, out: Path) -> None:
    """A plain-text brief for the assistants people now ask instead of searching."""
    profile = cv["profile"]

    pages = "\n".join(
        f"- [{route.title}]({route.url.format(base=base_url)}): {route.description}"
        for route in routes
        if route.indexable
    )

    # The timezone value carries its own parentheses — "EET (UTC+2)" — so it is joined
    # with a dash rather than wrapped again.
    location = profile["location"]
    if profile.get("timezone"):
        location += f" - {profile['timezone']}"

    contact = [
        f"- Location: {location}",
        f"- Email: {profile['email']}",
    ]
    for label, key in (("LinkedIn", "linkedIn"), ("GitHub", "gitHub")):
        if profile.get(key):
            contact.append(f"- {label}: {profile[key]}")
    for label, key in (("Availability", "availability"), ("Working arrangement", "relocation")):
        if profile.get(key):
            contact.append(f"- {label}: {profile[key]}")
    if profile.get("languages"):
        contact.append(f"- Languages: {'; '.join(profile['languages'])}")

    out.write_text(
        f"# {profile['name']}\n\n"
        f"> {profile['title']}. {cv['summary']}\n\n"
        "## Pages\n\n"
        f"{pages}\n\n"
        "## Contact\n\n"
        + "\n".join(contact)
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("publish_dir", type=Path, help="The published wwwroot to rewrite in place.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/")
    publish = args.publish_dir

    shell_path = publish / "index.html"
    if not shell_path.exists():
        print(f"FAIL  No index.html in {publish}", file=sys.stderr)
        return 1

    shell = shell_path.read_text(encoding="utf-8")

    # This script both reads publish/index.html as the shell and writes the home route
    # back over it. Run twice without a fresh publish in between, it would inject its
    # canonical links, boot preloads and prerendered body into an already-processed
    # page — every check would still pass while the home route silently carried
    # duplicated markup. Refuse instead.
    if '<link rel="canonical"' in shell or 'class="prerendered"' in shell:
        print(
            "FAIL  The shell is already prerendered — most likely a previous run of "
            "this script, whose output MSBuild's incremental publish then declined to "
            "overwrite. Restore a clean shell (delete publish/wwwroot/index.html, or "
            "publish with --no-incremental) and run this script again.",
            file=sys.stderr,
        )
        return 1

    cv = json.loads((publish / "data" / "cv.json").read_text(encoding="utf-8"))

    # Testimonials are optional the same way: a build must not fail because a
    # supplementary document is absent or empty.
    testimonials_path = publish / "data" / "testimonials.json"
    testimonials = (
        json.loads(testimonials_path.read_text(encoding="utf-8")).get("testimonials", [])
        if testimonials_path.exists()
        else []
    )

    # The manifest's description is the summary's first sentence. Written before
    # asset_versions() hashes the folder, so the manifest's ?v= covers the text this build
    # derived rather than the one the publish step copied.
    sentences = split_sentences(cv["summary"])
    write_manifest_description(publish / "manifest.webmanifest", sentences[0] if sentences else "")

    versions = asset_versions(publish)
    preloads = boot_preloads(publish)

    # The stylesheet first paint depends on, read once and inlined into every route.
    # Missing is fatal in the spirit of the PDF check below: a page without its CSS
    # would still look fine to every automated check while rendering unstyled.
    app_css_path = publish / "css" / "app.css"
    if not app_css_path.exists():
        print(f"FAIL  No css/app.css in {publish}", file=sys.stderr)
        return 1
    app_css = app_css_path.read_text(encoding="utf-8")

    # The vendored kit rides the same contract: its stylesheet is inlined into
    # first paint and its script is referenced from the shell by bare path. A
    # publish missing half the kit would serve pages referencing a file GitHub
    # Pages answers with its 404 page — the link does not break visibly, it just
    # quietly stops being the kit. Fatal for both files, never a silent skip.
    kit_css_path = publish / "kit" / "hairline.css"
    kit_js_path = publish / "kit" / "hairline.js"
    for kit_file in (kit_css_path, kit_js_path):
        if not kit_file.exists():
            print(
                f"FAIL  No {kit_file.relative_to(publish).as_posix()} in {publish} — "
                "a missing kit file must never silently ship.",
                file=sys.stderr,
            )
            return 1
    kit_css = kit_css_path.read_text(encoding="utf-8")

    # Stamp the service worker before asset_versions hashes it, so the ?v= version
    # covers the worker's source and the exact framework file set of this build. Any
    # change to either produces a new version URL — the browser refetches and replaces
    # the worker, and its activate step deletes the previous version's cache.
    sw_registration = ""
    sw_path = publish / "service-worker.js"
    if sw_path.exists():
        framework_names = sorted(p.name for p in (publish / "_framework").glob("*"))
        stamp_source = sw_path.read_text(encoding="utf-8") + "\n" + "\n".join(framework_names)
        stamp = hashlib.sha256(stamp_source.encode("utf-8")).hexdigest()[:10]
        sw_path.write_text(
            sw_path.read_text(encoding="utf-8").replace("__SW_VERSION__", stamp),
            encoding="utf-8",
        )
        versions = asset_versions(publish)

        sw_registration = (
            "<script>if('serviceWorker' in navigator){"
            "addEventListener('load',function(){"
            "navigator.serviceWorker.register("
            f"'service-worker.js?v={versions['service-worker.js']}');"
            "});}</script>"
        )

    # Testimonials are optional the same way: a build must not fail because a
    # supplementary document is absent or empty.
    testimonials_path = publish / "data" / "testimonials.json"
    testimonials = (
        json.loads(testimonials_path.read_text(encoding="utf-8")).get("testimonials", [])
        if testimonials_path.exists()
        else []
    )

    # The saved page carries the chrome its booted page has. Every route renders with
    # MainLayout.razor; the printable CV renders with EmptyLayout and gets none of it,
    # so the boot swap takes no header, dock or footer away there. The header's skip
    # link and the footer's "Back to top" name the route's own main element, so both
    # are built per route.
    routes = build_routes(cv, base_url, testimonials)

    for route in routes:
        if route.site_chrome:
            shell_header = static_shell_header(cv, route.path, include_testimonials=bool(testimonials))
            shell_footer = static_shell_footer(cv, route.path)
            dock = static_contact_dock(cv)
        else:
            shell_header = shell_footer = dock = ""
        page = render(
            route, shell, base_url, versions, preloads, app_css,
            shell_header, dock, sw_registration, kit_css, shell_footer,
        )

        if route.path == "":
            target = publish / "index.html"
        elif route.path == "404":
            # GitHub Pages serves this for any unknown path; the client router then
            # picks the route up for a person, while a bot gets a real 404 page.
            target = publish / "404.html"
        else:
            target = publish / route.path / "index.html"
            target.parent.mkdir(parents=True, exist_ok=True)

        target.write_text(page, encoding="utf-8")
        print(f"  {target.relative_to(publish)}  ({route.title})")

    write_sitemap(routes, base_url, publish / "sitemap.xml")
    write_robots(base_url, publish / "robots.txt")
    write_llms_txt(cv, routes, base_url, publish / "llms.txt")
    print("  sitemap.xml, robots.txt, llms.txt")

    for stale in STALE_SIDECARS:
        (publish / stale).unlink(missing_ok=True)

    if versions:
        print("  versioned: " + ", ".join(f"{a}?v={v}" for a, v in versions.items()))

    return verify(routes, publish)


CV_PDF_NAME = "Bahaa-Aldeen-Mohamed-CV.pdf"

# A one-page CV with a text layer does not come out under ~20 KB. Anything smaller is a
# renderer that produced a blank rather than a document.
MIN_PDF_BYTES = 20_000


def verify(routes: list[Route], publish: Path) -> int:
    """Fail the build on the defects that are invisible from the rendered site."""
    failures = verify_routes_are_distinct(routes) + verify_downloads(publish)

    if failures:
        print("\nFAIL  Publish-time checks did not pass:", file=sys.stderr)
        for failure in failures:
            print(f"  {failure}", file=sys.stderr)
        return 1

    # The 404 page has no canonical: it is served for every unknown address, so none is its own.
    print(f"\nOK    {len(routes)} routes, each with its own title and description; a canonical "
          "on every page that has an address of its own.")
    return 0


def verify_downloads(publish: Path) -> list[str]:
    """The CV download is linked from two pages; nothing else checks it is really there.

    A missing file is served by GitHub Pages as the 404 page, so the link does not break
    visibly — it just quietly stops being a CV.
    """
    pdf = publish / CV_PDF_NAME

    if not pdf.exists():
        return [f"{CV_PDF_NAME} is not in the published output, but /cv and / both link to it."]

    size = pdf.stat().st_size
    if size < MIN_PDF_BYTES:
        return [f"{CV_PDF_NAME} is only {size:,} bytes, which is too small to be the real CV."]

    return []


def verify_routes_are_distinct(routes: list[Route]) -> list[str]:
    """Fail the build if two routes would look like the same page to a crawler.

    This is the defect this script exists to fix, and it is invisible from the rendered
    site — every page looks right in a browser while the metadata is identical. Checking
    it here is the only place it gets caught.
    """
    failures: list[str] = []

    for field_name in ("title", "description"):
        seen: dict[str, str] = {}
        for route in routes:
            value = getattr(route, field_name)
            if value in seen:
                failures.append(
                    f"{field_name}: /{route.path} and /{seen[value]} share {value!r}"
                )
            seen[value] = route.path

    for route in routes:
        if len(route.title) > 70:
            failures.append(f"title: /{route.path} is {len(route.title)} chars; search results cut at ~60")
        if not route.description.strip():
            failures.append(f"description: /{route.path} is empty")

    return failures


if __name__ == "__main__":
    raise SystemExit(main())
