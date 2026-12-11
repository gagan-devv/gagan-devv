#!/usr/bin/env python3
"""Refresh the figures on the profile README, from live data only.

Writes two files:

  img/stats.svg   the floated card: contributions this year, merged pull
                  requests, own public repos, and the date it was measured
  README.md       only the marked regions: the card's alt text, the monthly
                  activity block, the language-mix list, and the figures note

Everything outside a `<!-- name:begin -->` / `<!-- name:end -->` pair is left
byte for byte alone, so the prose stays exactly as it was written.

Sources, all read live:

  contribution calendar  https://github.com/users/<user>/contributions
  merged pull requests   GitHub search: is:pr is:merged author:<user>
  own public repos       /users/<user>/repos and each repo's /languages

Every figure is checked before it is used: the calendar cells are summed and
compared with the total GitHub prints above them. If a figure cannot be
computed and verified, the card keeps its previous contents. It carries a
"measured" date, so it must never show a guessed number, or a date it did not
actually measure.

Runs nightly via .github/workflows/readme-stats.yml.
"""
import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.request

USER = "gagan-devv"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
CARD = os.path.join(ROOT, "img", "stats.svg")
README = os.path.join(ROOT, "README.md")
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))  # his clock, for the date label
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_FULL = ["January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December"]
BAR_FIELD = 18  # widest row of blocks in the activity chart
FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
WRAP = 93  # column the language-mix list wraps at


def warn(msg):
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::warning::{msg}")
    else:
        print(f"warning: {msg}")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def fetch(url, headers=None, tries=3):
    last = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={
            "User-Agent": "readme-stats",
            "Accept": "application/vnd.github+json",
            **(headers or {}),
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


def api(url):
    """Authenticated call, for the repo and languages endpoints."""
    headers = {"X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return json.loads(fetch(url, headers))


def api_public(url):
    """Unauthenticated call. The Actions token can only search the repo the
    workflow runs in, so a cross-repo search has to go out without it."""
    return json.loads(fetch(url, {"X-GitHub-Api-Version": "2022-11-28"}))


# ----------------------------------------------------------------- contributions
def contributions(year):
    """({month number: contributions}, year total) from the public calendar.

    The count for a day lives in a <tool-tip for="..."> keyed by that cell's id,
    not next to the cell in document order, so the two are joined by id. The sum
    is then checked against the total GitHub prints above the calendar.
    """
    page = fetch(f"https://github.com/users/{USER}/contributions"
                 f"?from={year}-01-01&to={year}-12-31")

    tips = {}
    for m in re.finditer(r'<tool-tip\b[^>]*\bfor="([^"]+)"[^>]*>([^<]*)</tool-tip>', page):
        n = re.match(r"\s*(\d+)", m.group(2))
        tips[m.group(1)] = int(n.group(1)) if n else 0

    cells = {}
    for m in re.finditer(r'<td\b[^>]*\bdata-date="(\d{4}-\d{2}-\d{2})"[^>]*\bid="([^"]+)"', page):
        cells[m.group(2)] = m.group(1)
    for m in re.finditer(r'<td\b[^>]*\bid="([^"]+)"[^>]*\bdata-date="(\d{4}-\d{2}-\d{2})"', page):
        cells[m.group(1)] = m.group(2)

    days = {date: tips[cell] for cell, date in cells.items() if cell in tips}
    if len(days) < 360:
        raise RuntimeError(f"calendar returned {len(days)} days, expected a full year")

    stated = re.search(r"([\d,]+)\s+contributions?\s+in\s+" + str(year), page)
    if not stated:
        raise RuntimeError("calendar page has no year total to check the sum against")
    claimed = int(stated.group(1).replace(",", ""))
    total = sum(days.values())
    if claimed != total:
        raise RuntimeError(f"calendar cells sum to {total}, the page says {claimed}")

    by_month = {}
    for date, n in days.items():
        if date.startswith(str(year)):
            by_month[int(date[5:7])] = by_month.get(int(date[5:7]), 0) + n
    return by_month, total


# --------------------------------------------------------------- merged requests
def merged_prs():
    data = api_public("https://api.github.com/search/issues"
                      f"?q=is%3Apr+is%3Amerged+author%3A{USER}&per_page=1")
    n = data.get("total_count")
    if not isinstance(n, int):
        raise RuntimeError(f"search returned {n!r}")
    if n >= 1000:
        raise RuntimeError(f"search caps at 1000 and returned {n}; count is not exact")
    return n


# -------------------------------------------------------------------- own repos
def own_repos():
    repos, page = [], 1
    while True:
        batch = api(f"https://api.github.com/users/{USER}/repos"
                    f"?type=owner&per_page=100&page={page}")
        if not batch:
            break
        repos.extend(batch)
        page += 1
    if not repos:
        raise RuntimeError("no repos returned")
    return [r for r in repos if not r.get("fork")], len(repos)


def lang_mix(own):
    """[(language, whole percent)] for the top four, by bytes across own repos."""
    totals = {}
    for repo in own:
        for name, n in api(repo["languages_url"]).items():
            totals[name] = totals.get(name, 0) + n
    if not totals:
        raise RuntimeError("no language bytes returned")
    size = sum(totals.values())
    ranked = sorted(totals.items(), key=lambda kv: -kv[1])[:4]
    return [(name, int(n * 100 / size + 0.5)) for name, n in ranked]


# ------------------------------------------------------------------------- card
def render_card(year_total, year, prs, own_count, measured):
    aria = (f"{year_total:,} contributions in {year}, {prs} merged pull requests, "
            f"{own_count} public repos of my own")
    label = f"MEASURED {measured.day} {MONTHS[measured.month - 1].upper()} {measured.year}"
    rows = [(f"{year_total:,}", f"contributions in {year}", "#3fb950"),
            (str(prs), "pull requests merged", "#58a6ff"),
            (str(own_count), "public repos of my own", "#d29922")]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="280" height="118" '
        f'viewBox="0 0 280 118" role="img" aria-label="{aria}">',
        '  <rect x="0.5" y="0.5" width="279" height="117" rx="10" fill="#0d1117" '
        'stroke="#30363d"/>',
        f'  <text x="14" y="22" font-family="{FONT}" font-size="10.5" '
        f'fill="#6e7681" letter-spacing="0.6">{label}</text>',
    ]
    for (num, text, colour), y in zip(rows, (42, 72, 102)):
        out.append(f'  <text x="86" y="{y}" text-anchor="end" font-family="{FONT}" '
                   f'font-size="21" font-weight="700" fill="{colour}">{num}</text>')
        out.append(f'  <text x="98" y="{y}" font-family="{FONT}" font-size="12" '
                   f'fill="#8b949e">{text}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ------------------------------------------------------------------ readme parts
def swap(text, name, body):
    """Replace whatever sits between the named markers."""
    begin, end = f"<!-- {name}:begin -->", f"<!-- {name}:end -->"
    if begin not in text or end not in text:
        raise RuntimeError(f"README has no {name} markers")
    head, rest = text.split(begin, 1)
    _, tail = rest.split(end, 1)
    return f"{head}{begin}{body}{end}{tail}"


def safe_swap(text, name, body):
    try:
        return swap(text, name, body)
    except RuntimeError as exc:
        warn(f"{exc}; that section was left as it is")
        return text


def card_md(year_total, year, prs, own_count):
    alt = (f"{year_total:,} contributions in {year}, {prs} merged pull requests, "
           f"{own_count} public repos of my own")
    return (f'\n<img align="right" width="280" src="img/stats.svg" '
            f'alt="{alt}" />\n')


def activity_md(by_month, today):
    done = [(m, by_month.get(m, 0)) for m in range(1, today.month)]
    body = "\n\n"
    if done:
        widest = max(n for _, n in done) or 1
        rows = []
        for m, n in done:
            blocks = int(n * BAR_FIELD / widest + 0.5)
            bars = "█" * blocks
            rows.append(f"{MONTHS[m - 1]} {bars:<{BAR_FIELD}} {n:>3}")
        body += "```\n" + "\n".join(rows) + "\n```\n\n"
    days = today.day
    plural = "day" if days == 1 else "days"
    return (f"{body}{MONTHS_FULL[today.month - 1]} so far: {by_month.get(today.month, 0):,} "
            f"contributions in {days} {plural}.\n")


def langs_md(mix, prefix_len):
    items = [f"{name} {pct}%" for name, pct in mix]
    lines, col = [], prefix_len
    for i, item in enumerate(items):
        piece = item + ("," if i < len(items) - 1 else "")
        if not lines:
            lines.append(piece)
            col += len(piece)
        elif col + 1 + len(piece) <= WRAP:
            lines[-1] += " " + piece
            col += 1 + len(piece)
        else:
            lines.append(piece)
            col = len(piece)
    return "\n".join(lines)


def figures_md(year_total, year, prs, own_count, total_repos, measured):
    day = f"{measured.day} {MONTHS[measured.month - 1]} {measured.year}"
    return (f"\n<!-- figures read {day}: {year_total:,} contributions in {year} "
            f"(GitHub calendar), {prs} merged PRs (GitHub search, public repos), "
            f"{own_count} own public repos of {total_repos} -->\n")


def langs_prefix_len(readme):
    for line in readme.splitlines():
        if "<!-- langs:begin -->" in line:
            return len(line.split("<!-- langs:begin -->")[0])
    return 0


# ------------------------------------------------------------------------- main
def main():
    today = dt.datetime.now(IST).date()
    year = today.year

    year_total, by_month = None, None
    try:
        by_month, year_total = contributions(year)
    except Exception as exc:  # noqa: BLE001 - one bad source must not sink the rest
        warn(f"contribution calendar not usable this run: {exc}")

    prs = None
    try:
        prs = merged_prs()
    except Exception as exc:  # noqa: BLE001
        warn(f"merged pull request count not usable this run: {exc}")

    own, total_repos = None, None
    try:
        own, total_repos = own_repos()
    except Exception as exc:  # noqa: BLE001
        warn(f"repo list not usable this run: {exc}")

    mix = None
    if own is not None:
        try:
            mix = lang_mix(own)
        except Exception as exc:  # noqa: BLE001
            warn(f"language mix not usable this run: {exc}")

    own_count = len(own) if own else 0
    card_ready = year_total is not None and prs is not None and own_count > 0

    changed = []

    if card_ready:
        card = render_card(year_total, year, prs, own_count, today)
        previous = read(CARD) if os.path.exists(CARD) else ""
        if card != previous:
            write(CARD, card)
            changed.append("img/stats.svg")

    readme = read(README)
    before = readme

    if card_ready:
        readme = safe_swap(readme, "stats-card",
                           card_md(year_total, year, prs, own_count))
        readme = safe_swap(readme, "figures",
                           figures_md(year_total, year, prs, own_count,
                                      total_repos, today))
    if year_total is not None:
        readme = safe_swap(readme, "activity", activity_md(by_month, today))
    if mix:
        readme = safe_swap(readme, "langs", langs_md(mix, langs_prefix_len(readme)))

    if readme != before:
        write(README, readme)
        changed.append("README.md")

    if card_ready:
        print(f"card: {year_total:,} contributions in {year}, {prs} merged PRs, "
              f"{own_count} own repos of {total_repos}, measured {today}")
    if mix:
        print("languages: " + ", ".join(f"{n} {p}%" for n, p in mix))
    print("changed: " + (", ".join(changed) if changed else "nothing"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
