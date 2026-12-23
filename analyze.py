
import csv
import difflib
import io
import json
import math
import os
import re
import unicodedata
import zipfile

from datetime import datetime
from zoneinfo import ZoneInfo

import requests


# ============================================================
# BONAFIDE AI - CROSS-COMPETITION FOOTBALL ANALYSIS
# ============================================================

API_URL = "https://api.sportstatsapi.com/api/v1"
API_KEY = os.getenv("SPORTSTATS_API_KEY", "").strip()
SPORTSTATS_MATCHES_URL = f"{API_URL}/soccer/matches"
SPORTSTATS_ATTRIBUTION_URL = "https://sportstatsapi.com"
MAX_MATCH_PAGES = 20

TIMEZONE = os.getenv("TIMEZONE", "America/Chicago")
OUTPUT_FILE = "docs/data.json"

SEASON_CODE = "2627"

LEAGUE_INDEX_URL = (
    "https://raw.githubusercontent.com/"
    "oladeeayo/open-matchday/master/LEAGUE_INDEX.md"
)

DATA_ZIP_URL = (
    "https://github.com/"
    "oladeeayo/open-matchday/archive/refs/heads/master.zip"
)

MIN_PROBABILITY = 62.0
MAX_FIXTURES = 500
REQUIRED_FORM_MATCHES = 10

HEADERS = {
    "User-Agent": "BONAFIDE-AI-Football-Predictor/2.0"
}

GENERIC_COMPETITIONS = {
    "cup",
    "league",
    "division",
    "divisions"
}

CLUB_WORDS = {
    "fc", "cf", "sc", "afc", "ac", "as",
    "fk", "kf", "sk", "sv", "club",
    "football", "soccer"
}


# ============================================================
# DOWNLOAD
# ============================================================

def download(url, timeout=120):

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=timeout
    )

    response.raise_for_status()

    return response


# ============================================================
# SPORTSTATSAPI FIXTURES AND RESULTS
# ============================================================

def fetch_sportstats_matches(date_from, date_to):
    """Fetch each calendar day separately so one busy date cannot crowd out today."""
    if not API_KEY:
        raise RuntimeError(
            "SPORTSTATS_API_KEY is missing. "
            "Check GitHub Settings > Secrets and variables > Actions."
        )

    from datetime import date as date_type, timedelta
    import time

    matches_by_id = {}
    current_day = date_type.fromisoformat(date_from)
    last_day = date_type.fromisoformat(date_to)
    request_count = 0

    while current_day <= last_day:
        day = current_day.isoformat()
        offset = 0

        for page in range(MAX_MATCH_PAGES):
            if request_count:
                # Free plan allows up to five requests per minute.
                time.sleep(12)

            response = requests.get(
                SPORTSTATS_MATCHES_URL,
                headers={"Authorization": f"Bearer {API_KEY}"},
                params={"date": day, "limit": 100, "offset": offset, "order": "asc"},
                timeout=45
            )
            request_count += 1
            response.raise_for_status()
            body = response.json()

            if body.get("success") is False:
                raise RuntimeError(
                    f"SportStatsAPI unsuccessful response: "
                    f"{body.get('error') or body.get('message') or body}"
                )

            page_matches = body.get("data", [])
            if not isinstance(page_matches, list):
                raise RuntimeError("SportStatsAPI response 'data' was not a list.")

            for match in page_matches:
                match_id = match.get("id")
                key = str(match_id) if match_id is not None else json.dumps(match, sort_keys=True)
                matches_by_id[key] = match

            meta = body.get("meta") or {}
            print(
                f"SportStatsAPI {day}: {len(page_matches)} matches "
                f"(total reported: {meta.get('total', 'unknown')})"
            )

            if not meta.get("has_more") or not page_matches:
                break

            offset = int(meta.get("offset", offset)) + len(page_matches)

        current_day += timedelta(days=1)

    matches = list(matches_by_id.values())
    print(
        f"SportStatsAPI matches loaded: {len(matches)} "
        f"({date_from} to {date_to}, {request_count} requests)"
    )
    return matches

def sportstats_match_status(match):
    return str(match.get("status") or "").strip().upper()


def normalize_sportstats_fixture(match):
    home_team = match.get("home_team") or {}
    away_team = match.get("away_team") or {}
    kickoff = match.get("start_at")
    if not kickoff:
        start_date = match.get("start_date") or ""
        start_time = match.get("start_time") or "00:00"
        if start_date:
            kickoff = f"{start_date}T{start_time}:00Z"
    try:
        kickoff_dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
        if kickoff_dt.tzinfo is None:
            kickoff_dt = kickoff_dt.replace(tzinfo=ZoneInfo("UTC"))
        kickoff = kickoff_dt.astimezone(ZoneInfo(TIMEZONE)).isoformat()
    except (TypeError, ValueError):
        kickoff = ""

    status = sportstats_match_status(match)
    status_code = str(match.get("status_code") or "").strip().lower()

    # SportStatsAPI may provide country separately or prefix it to
    # league_name (for example, "Australia: A-League Women").
    raw_league = match.get("league_name") or "Competition"
    raw_country = match.get("country") or ""
    league_obj = match.get("league") or match.get("competition") or {}

    if isinstance(raw_country, dict):
        raw_country = (
            raw_country.get("display_name")
            or raw_country.get("name")
            or ""
        )
    if not raw_country and isinstance(league_obj, dict):
        nested_country = league_obj.get("country") or {}
        if isinstance(nested_country, dict):
            raw_country = (
                nested_country.get("display_name")
                or nested_country.get("name")
                or ""
            )
        elif isinstance(nested_country, str):
            raw_country = nested_country

    league_name = str(raw_league)
    country = str(raw_country).strip()
    if not country and ":" in league_name:
        possible_country, possible_league = league_name.split(":", 1)
        if possible_country.strip() and possible_league.strip():
            country = possible_country.strip()
            league_name = possible_league.strip()

    return {
        "fixture": {"id": match.get("id"), "date": kickoff,
                    "status": {"short": status, "long": status}},
        "teams": {
            "home": {"name": home_team.get("display_name") or home_team.get("name") or "Unknown"},
            "away": {"name": away_team.get("display_name") or away_team.get("name") or "Unknown"}
        },
        "league": {"name": league_name, "country": country},
        "provider_status_code": status_code,
        "provider_match": match
    }


def fetch_pitchapi_today_fixtures(local_date):
    """Fetch all PitchAPI fixtures falling on the requested local calendar day."""
    api_key = os.getenv("PITCHAPI_KEY", "").strip()
    if not api_key:
        print("PitchAPI: PITCHAPI_KEY secret not configured; using SportStatsAPI fixtures only.")
        return []

    from datetime import timedelta
    local_zone = ZoneInfo(TIMEZONE)
    local_start = datetime.strptime(local_date, "%Y-%m-%d").replace(tzinfo=local_zone)
    local_end = local_start + timedelta(days=1)
    utc_start = local_start.astimezone(ZoneInfo("UTC")).date()
    utc_end = (local_end - timedelta(microseconds=1)).astimezone(ZoneInfo("UTC")).date()

    matches_by_id = {}
    current_day = utc_start
    while current_day <= utc_end:
        day = current_day.isoformat()
        response = requests.get(
            f"https://api.pitchapi.dev/v1/date/{day}",
            headers={"X-API-KEY": api_key},
            params={"status": "upcoming"},
            timeout=45
        )
        response.raise_for_status()
        body = response.json()
        if body.get("error"):
            raise RuntimeError(f"PitchAPI error for {day}: {body['error']}")
        day_matches = (body.get("data") or {}).get("matches") or []
        if not isinstance(day_matches, list):
            raise RuntimeError(f"PitchAPI returned an invalid matches list for {day}.")
        for match in day_matches:
            match_id = match.get("id")
            key = str(match_id) if match_id is not None else json.dumps(match, sort_keys=True)
            matches_by_id[key] = match
        print(f"PitchAPI {day}: {len(day_matches)} upcoming fixtures")
        current_day += timedelta(days=1)

    fixtures = []
    for match in matches_by_id.values():
        home_team = match.get("home_team") or {}
        away_team = match.get("away_team") or {}
        league = match.get("league") or {}
        kickoff_raw = match.get("time_utc") or match.get("kickoff") or match.get("date")
        try:
            kickoff_dt = datetime.fromisoformat(str(kickoff_raw).replace("Z", "+00:00"))
            if kickoff_dt.tzinfo is None:
                kickoff_dt = kickoff_dt.replace(tzinfo=ZoneInfo("UTC"))
            kickoff = kickoff_dt.astimezone(local_zone).isoformat()
        except (TypeError, ValueError):
            continue
        if kickoff[:10] != local_date:
            continue
        fixtures.append({
            "fixture": {
                "id": match.get("id"),
                "date": kickoff,
                "status": {"short": "NS", "long": "Not started"}
            },
            "teams": {
                "home": {"name": home_team.get("name") or home_team.get("display_name") or "Unknown"},
                "away": {"name": away_team.get("name") or away_team.get("display_name") or "Unknown"}
            },
            "league": {
                "name": league.get("name") or match.get("league_name") or "Competition",
                "country": league.get("country") or match.get("country") or ""
            },
            "provider": "pitchapi",
            "provider_match": match
        })
    print(f"PitchAPI fixtures for local date {local_date}: {len(fixtures)}")
    return fixtures


def merge_fixture_sources(*fixture_groups):
    """Merge provider fixture lists without double-counting kickoff/team duplicates."""
    merged = {}
    for group in fixture_groups:
        for fixture in group:
            home = normalize(fixture.get("teams", {}).get("home", {}).get("name", ""))
            away = normalize(fixture.get("teams", {}).get("away", {}).get("name", ""))
            kickoff = fixture.get("fixture", {}).get("date", "")
            key = (kickoff[:16], home, away)
            if key not in merged or fixture.get("provider") == "pitchapi":
                merged[key] = fixture
    return sorted(merged.values(), key=lambda item: item.get("fixture", {}).get("date", ""))


def get_today_fixtures(date, matches):
    fixtures = []
    status_counts = {}
    local_dates = {}
    scheduled_statuses = {
        "NS", "TBD", "SCHEDULED", "NOT STARTED", "UPCOMING",
        "FIXTURE", "PENDING", "TO BE PLAYED"
    }
    excluded_statuses = {
        "FT", "AET", "PEN", "LIVE", "IN PLAY", "IN-PLAY",
        "1H", "2H", "HT", "BREAK", "ET", "BT",
        "CANC", "CANCELLED", "POSTPONED", "ABD", "ABANDONED", "ABAN.",
        "AWD", "WO", "WALKOVER"
    }

    for match in matches:
        fixture = normalize_sportstats_fixture(match)
        kickoff = fixture.get("fixture", {}).get("date", "")
        status = str(fixture.get("fixture", {}).get("status", {}).get("short", "")).strip().upper()
        status_code = str(fixture.get("provider_status_code", "")).strip().upper()
        status_counts[status or "(blank)"] = status_counts.get(status or "(blank)", 0) + 1
        if kickoff:
            match_date = kickoff[:10]
            local_dates[match_date] = local_dates.get(match_date, 0) + 1
        else:
            continue
        if match_date != date:
            continue
        if status in excluded_statuses or status_code in excluded_statuses:
            continue
        if status in scheduled_statuses or status_code in scheduled_statuses or not status:
            fixtures.append(fixture)

    print(f"SportStatsAPI status distribution: {status_counts}")
    print(f"SportStatsAPI local kickoff dates: {local_dates}")
    print(f"Scheduled fixtures for {date}: {len(fixtures)}")
    return fixtures


# ============================================================
# NORMALIZATION AND MATCHING
# ============================================================

def normalize(value):

    value = str(value or "").strip().lower()

    value = unicodedata.normalize("NFKD", value)

    value = "".join(
        char for char in value
        if not unicodedata.combining(char)
    )

    value = re.sub(
        r"[^a-z0-9]+",
        " ",
        value
    )

    return " ".join(value.split())


def is_restricted_youth_competition(league_name):
    """Exclude U21 and U23 competitions, regardless of common label formatting."""
    name = str(league_name or "").lower()
    return bool(re.search(
        r"(?<![a-z0-9])(?:under[\s-]*21|u[\s-]*21|under[\s-]*23|u[\s-]*23)(?![0-9])",
        name
    ))


def team_compare_name(value):

    words = normalize(value).split()

    words = [
        word for word in words
        if word not in CLUB_WORDS
    ]

    return " ".join(words)


def token_similarity(first, second):

    first_tokens = set(normalize(first).split())
    second_tokens = set(normalize(second).split())

    if not first_tokens or not second_tokens:
        return 0.0

    intersection = len(first_tokens & second_tokens)

    return (
        2.0 * intersection
        / (len(first_tokens) + len(second_tokens))
    )


def team_similarity(first, second):

    first = team_compare_name(first)
    second = team_compare_name(second)

    if not first or not second:
        return 0.0

    if first == second:
        return 1.0

    sequence_score = difflib.SequenceMatcher(
        None,
        first,
        second
    ).ratio()

    token_score = token_similarity(
        first,
        second
    )

    return max(
        sequence_score,
        token_score
    )


def competition_similarity(first, second):

    first = normalize(first)
    second = normalize(second)

    if not first or not second:
        return 0.0

    if first == second:
        return 1.0

    sequence_score = difflib.SequenceMatcher(
        None,
        first,
        second
    ).ratio()

    token_score = token_similarity(
        first,
        second
    )

    first_tokens = set(first.split())
    second_tokens = set(second.split())

    containment_score = 0.0

    if (
        len(first_tokens) >= 2
        and len(second_tokens) >= 2
    ):

        if first_tokens.issubset(second_tokens):
            containment_score = 0.92

        elif second_tokens.issubset(first_tokens):
            containment_score = 0.92

    return max(
        sequence_score,
        token_score,
        containment_score
    )


# ============================================================
# COMPETITION INDEX
# ============================================================

def load_league_index():

    print("Downloading competition index...")

    response = download(
        LEAGUE_INDEX_URL,
        timeout=45
    )

    competitions = []

    for line in response.text.splitlines():

        line = line.strip()

        if not line or "|" not in line:
            continue

        cells = [
            cell.strip()
            for cell in line.strip("|").split("|")
        ]

        if len(cells) < 3:
            continue

        folder = cells[0].strip().strip("`")
        league = cells[1].strip()
        country = cells[2].strip()

        if normalize(folder) == "folder":
            continue

        if not folder or not league or not country:
            continue

        if set(folder) <= {"-", ":"}:
            continue

        competitions.append({
            "folder": folder,
            "league": league,
            "country": country
        })

    unique = {
        item["folder"]: item
        for item in competitions
    }

    competitions = list(unique.values())

    print(
        f"Competition index loaded: {len(competitions)} competitions."
    )

    if not competitions:
        raise RuntimeError(
            "No competitions were found in LEAGUE_INDEX.md."
        )

    return competitions


# ============================================================
# LOAD COMPLETED MATCH RESULTS
# ============================================================

def load_results(competitions):

    print("Downloading football results dataset...")

    response = download(
        DATA_ZIP_URL,
        timeout=180
    )

    index_by_folder = {
        item["folder"]: item
        for item in competitions
    }

    results_by_folder = {}
    total_rows = 0

    with zipfile.ZipFile(
        io.BytesIO(response.content)
    ) as archive:

        files = [
            name
            for name in archive.namelist()
            if name.endswith(
                f"results_{SEASON_CODE}.csv"
            )
            and "/data/" in name
        ]

        print(
            f"Results files discovered: {len(files)}"
        )

        for filename in files:

            parts = filename.split("/")

            if len(parts) < 3:
                continue

            folder = parts[-2]

            if folder not in index_by_folder:
                continue

            rows = []

            try:

                with archive.open(filename) as file:

                    text_file = io.TextIOWrapper(
                        file,
                        encoding="utf-8-sig",
                        newline=""
                    )

                    reader = csv.DictReader(text_file)

                    for row in reader:

                        home = row.get("home")
                        away = row.get("away")
                        match_date = row.get("date")

                        try:

                            home_goals = int(
                                row.get("ft_home", "")
                            )

                            away_goals = int(
                                row.get("ft_away", "")
                            )

                        except (TypeError, ValueError):
                            continue

                        if not home or not away or not match_date:
                            continue

                        rows.append({
                            "date": match_date,
                            "home": home.strip(),
                            "away": away.strip(),
                            "home_goals": home_goals,
                            "away_goals": away_goals,
                            "folder": folder,
                            "country": index_by_folder[folder]["country"],
                            "league": index_by_folder[folder]["league"]
                        })

            except Exception as error:

                print(
                    f"Could not read {folder}: {error}"
                )

                continue

            if rows:

                rows.sort(
                    key=lambda item: item["date"],
                    reverse=True
                )

                results_by_folder[folder] = rows
                total_rows += len(rows)

    print(
        f"Competitions with completed results: "
        f"{len(results_by_folder)}"
    )

    print(
        f"Completed matches loaded: {total_rows}"
    )

    if not results_by_folder:
        raise RuntimeError(
            "No completed match results were loaded."
        )

    return results_by_folder


# ============================================================
# BUILD CROSS-COMPETITION HISTORY POOLS
# ============================================================

def build_history_pools(results_by_folder):

    country_pool = {}
    global_pool = []

    for rows in results_by_folder.values():

        for row in rows:

            country_key = normalize(row["country"])

            country_pool.setdefault(
                country_key,
                []
            ).append(row)

            global_pool.append(row)

    # Remove duplicate match rows. A match can appear in
    # more than one competition or source file.
    def deduplicate(rows):

        unique = {}

        for row in rows:

            key = (
                row["date"],
                normalize(row["home"]),
                normalize(row["away"]),
                row["home_goals"],
                row["away_goals"]
            )

            unique[key] = row

        result = list(unique.values())

        result.sort(
            key=lambda item: item["date"],
            reverse=True
        )

        return result

    for country in list(country_pool.keys()):

        country_pool[country] = deduplicate(
            country_pool[country]
        )

    global_pool = deduplicate(global_pool)

    print(
        f"Country history pools built: {len(country_pool)}"
    )

    print(
        f"Unique historical matches in global pool: "
        f"{len(global_pool)}"
    )

    return country_pool, global_pool


# ============================================================
# COMPETITION MATCHING
# ============================================================

def find_competition(api_league, competitions):

    league_name = api_league.get("name", "")

    country_name = normalize(
        api_league.get("country", "")
    )

    exact = [
        competition
        for competition in competitions
        if normalize(competition["league"])
        == normalize(league_name)
        and normalize(competition["country"])
        == country_name
    ]

    if len(exact) == 1:
        return exact[0], "EXACT"

    if len(exact) > 1:
        return None, "AMBIGUOUS_EXACT"

    if normalize(league_name) in GENERIC_COMPETITIONS:
        return None, "GENERIC_COMPETITION_NAME"

    same_country = [
        competition
        for competition in competitions
        if normalize(competition["country"]) == country_name
    ]

    if not same_country:
        return None, "COUNTRY_NOT_FOUND"

    scored = []

    for competition in same_country:

        score = competition_similarity(
            league_name,
            competition["league"]
        )

        scored.append((
            score,
            competition
        ))

    scored.sort(
        key=lambda item: item[0],
        reverse=True
    )

    if not scored:
        return None, "NO_COMPETITION_CANDIDATES"

    best_score, best_competition = scored[0]

    second_score = (
        scored[1][0]
        if len(scored) > 1
        else 0.0
    )

    if best_score < 0.78:
        return None, "NO_CONFIDENT_COMPETITION_MATCH"

    if (
        len(scored) > 1
        and best_score - second_score < 0.08
    ):
        return None, "AMBIGUOUS_FUZZY_MATCH"

    return best_competition, "FUZZY"


# ============================================================
# TEAM NAME RESOLUTION ACROSS COMPETITIONS
# ============================================================

def find_team_aliases(team_name, rows):

    target = team_compare_name(team_name)

    if not target:
        return None, "INVALID_TEAM_NAME"

    available = set()

    for row in rows:
        available.add(row["home"])
        available.add(row["away"])

    # Exact normalized match first.
    exact = [
        name
        for name in available
        if team_compare_name(name) == target
    ]

    if len(exact) == 1:
        return {exact[0]}, "EXACT"

    if len(exact) > 1:
        return None, "AMBIGUOUS_EXACT_TEAM"

    scores = []

    for name in available:

        score = team_similarity(
            team_name,
            name
        )

        scores.append((
            score,
            name
        ))

    scores.sort(
        key=lambda item: item[0],
        reverse=True
    )

    if not scores:
        return None, "TEAM_NOT_FOUND"

    best_score, best_name = scores[0]

    second_score = (
        scores[1][0]
        if len(scores) > 1
        else 0.0
    )

    # Fuzzy matches must be reasonably strong.
    if best_score < 0.76:
        return None, "TEAM_NOT_FOUND"

    # Do not guess when two different names are similarly close.
    if (
        len(scores) > 1
        and best_score - second_score < 0.06
    ):
        return None, "AMBIGUOUS_TEAM_MATCH"

    # Other spellings of the same team can appear in other
    # competitions. Include close variants only when they
    # are also strongly similar to the requested name.
    aliases = set()

    for score, name in scores:

        if score >= max(0.78, best_score - 0.12):
            aliases.add(name)

    aliases.add(best_name)

    return aliases, "FUZZY"


# ============================================================
# LAST TEN MATCHES FROM ALL AVAILABLE COMPETITIONS
# ============================================================

def team_form_from_history(
    team_name,
    rows,
    cutoff_date
):

    aliases, match_status = find_team_aliases(
        team_name,
        rows
    )

    if not aliases:
        return None, match_status

    alias_keys = {
        normalize(name)
        for name in aliases
    }

    matches = []

    for row in rows:

        # Never use matches on or after the fixture date.
        if row["date"] >= cutoff_date:
            continue

        home_key = normalize(row["home"])
        away_key = normalize(row["away"])

        if home_key in alias_keys:

            matches.append({
                "date": row["date"],
                "gf": row["home_goals"],
                "ga": row["away_goals"],
                "opponent": row["away"],
                "venue": "Home",
                "competition": row["league"]
            })

        elif away_key in alias_keys:

            matches.append({
                "date": row["date"],
                "gf": row["away_goals"],
                "ga": row["home_goals"],
                "opponent": row["home"],
                "venue": "Away",
                "competition": row["league"]
            })

    # Deduplicate by date, opponent, score and venue.
    unique_matches = {}

    for match in matches:

        key = (
            match["date"],
            normalize(match["opponent"]),
            match["gf"],
            match["ga"],
            match["venue"]
        )

        unique_matches[key] = match

    matches = list(unique_matches.values())

    matches.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    matches = matches[:REQUIRED_FORM_MATCHES]

    if len(matches) < REQUIRED_FORM_MATCHES:

        return None, (
            f"ONLY_{len(matches)}_MATCHES_FOUND"
        )

    goals_for = sum(
        match["gf"]
        for match in matches
    )

    goals_against = sum(
        match["ga"]
        for match in matches
    )

    return {
        "gf": goals_for / REQUIRED_FORM_MATCHES,
        "ga": goals_against / REQUIRED_FORM_MATCHES,
        "played": REQUIRED_FORM_MATCHES,
        "matches": matches,
        "matched_names": sorted(aliases)
    }, match_status


# ============================================================
# COUNTRY / GLOBAL HISTORY SELECTION
# ============================================================

def get_team_form(
    team_name,
    country,
    cutoff_date,
    country_pool,
    global_pool
):

    country_key = normalize(country)

    rows = country_pool.get(country_key, [])

    # First try the fixture's country.
    if rows:

        form, status = team_form_from_history(
            team_name,
            rows,
            cutoff_date
        )

        if form:
            return form, status, "COUNTRY"

        # If country lookup cannot identify the team,
        # try global history. Global matches must still
        # pass the same ambiguity checks.
        global_form, global_status = team_form_from_history(
            team_name,
            global_pool,
            cutoff_date
        )

        if global_form:
            return global_form, global_status, "GLOBAL"

        return None, (
            f"COUNTRY_{status}; GLOBAL_{global_status}"
        ), "NONE"

    # International competitions or countries not in
    # the historical index use the global pool.
    form, status = team_form_from_history(
        team_name,
        global_pool,
        cutoff_date
    )

    if form:
        return form, status, "GLOBAL"

    return None, status, "NONE"


# ============================================================
# POISSON MODEL
# ============================================================

def poisson(lam, goals):

    return (
        math.exp(-lam)
        * (lam ** goals)
        / math.factorial(goals)
    )


def calculate_probabilities(home_xg, away_xg):
    """Generate a consistent probability for every supported goal market."""
    limit = 16
    home_probs = [poisson(home_xg, goals) for goals in range(limit)]
    away_probs = [poisson(away_xg, goals) for goals in range(limit)]
    markets = {
        "Home win": 0.0, "Draw": 0.0, "Away win": 0.0,
        "Home or Draw (1X)": 0.0, "Away or Draw (X2)": 0.0,
        "Home or Away (12)": 0.0,
        "Both teams to score — Yes": 0.0,
        "Both teams to score — No": 0.0
    }
    total_probabilities = [0.0] * (limit * 2 - 1)
    for hg, hp in enumerate(home_probs):
        for ag, ap in enumerate(away_probs):
            probability = hp * ap
            total = hg + ag
            total_probabilities[total] += probability
            if hg > ag:
                markets["Home win"] += probability
            elif hg == ag:
                markets["Draw"] += probability
            else:
                markets["Away win"] += probability
            if hg >= ag:
                markets["Home or Draw (1X)"] += probability
            if ag >= hg:
                markets["Away or Draw (X2)"] += probability
            if hg != ag:
                markets["Home or Away (12)"] += probability
            if hg > 0 and ag > 0:
                markets["Both teams to score — Yes"] += probability

    markets["Both teams to score — No"] = 1.0 - markets["Both teams to score — Yes"]
    for line in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5):
        threshold = int(line + 0.5)
        under_probability = sum(total_probabilities[:threshold])
        markets[f"Under {line} goals"] = under_probability
        markets[f"Over {line} goals"] = max(0.0, 1.0 - under_probability)

    for side, probs in (("Home", home_probs), ("Away", away_probs)):
        for line in (0.5, 1.5, 2.5):
            threshold = int(line + 0.5)
            under_probability = sum(probs[:threshold])
            markets[f"{side} team under {line} goals"] = under_probability
            markets[f"{side} team over {line} goals"] = max(0.0, 1.0 - under_probability)
    return markets


# ============================================================
# PERFORMANCE TRACKER
# ============================================================

PERFORMANCE_FILE = "docs/performance.json"
FINAL_FIXTURE_STATUSES = {"FT", "AET", "PEN", "FINISHED", "FULL TIME", "AFTER EXTRA TIME", "AFTER PENALTIES"}
VOID_FIXTURE_STATUSES = {"CANC", "ABD", "AWD", "WO", "CANCELLED", "POSTPONED", "ABANDONED", "WALKOVER"}


def match_result_for_prediction(prediction, provider_matches, now):
    """Match a pending prediction to the batch feed by local date and both teams."""
    kickoff = prediction.get("kickoff") or ""
    try:
        kickoff_dt = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
        if kickoff_dt.tzinfo is None:
            kickoff_dt = kickoff_dt.replace(tzinfo=now.tzinfo)
        if kickoff_dt.timestamp() > now.timestamp():
            return None
        prediction_date = kickoff_dt.astimezone(ZoneInfo(TIMEZONE)).date().isoformat()
    except (TypeError, ValueError):
        return None
    home_name = prediction.get("home") or ""
    away_name = prediction.get("away") or ""
    candidates = []
    for match in provider_matches:
        fixture = normalize_sportstats_fixture(match)
        match_kickoff = fixture.get("fixture", {}).get("date") or ""
        if not match_kickoff or match_kickoff[:10] != prediction_date:
            continue
        home = fixture["teams"]["home"]["name"]
        away = fixture["teams"]["away"]["name"]
        hs = team_similarity(home_name, home)
        aws = team_similarity(away_name, away)
        if hs >= 0.90 and aws >= 0.90:
            candidates.append((hs + aws, match))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] - candidates[1][0] < 0.03:
        return None
    match = candidates[0][1]
    yellow_cards = None
    if "yellow cards" in str(prediction.get("market", "")).lower():
        api_key = os.getenv("PITCHAPI_KEY", "").strip()
        match_id = match.get("id")
        if api_key and match_id:
            try:
                response = requests.get(
                    f"https://api.pitchapi.dev/v1/matches/{match_id}/events",
                    headers={"X-API-KEY": api_key},
                    timeout=25
                )
                response.raise_for_status()
                body = response.json()
                events = (body.get("data") or {}).get("events")
                if isinstance(events, list):
                    yellow_cards = sum(
                        1 for event in events
                        if "yellow" in normalize(event.get("event_type") or event.get("type") or "")
                        and "second" not in normalize(event.get("event_type") or event.get("type") or "")
                        and "red" not in normalize(event.get("event_type") or event.get("type") or "")
                    )
            except (requests.RequestException, ValueError) as error:
                print(f"Yellow-card settlement data unavailable for {match_id}: {error}")
    return {
        "status": sportstats_match_status(match),
        "status_code": str(match.get("status_code") or "").strip().lower(),
        "home_goals": (match.get("home_team") or {}).get("score"),
        "away_goals": (match.get("away_team") or {}).get("score"),
        "match_id": match.get("id"),
        "yellow_cards": yellow_cards if yellow_cards is not None else match.get("yellow_cards_total")
    }


def evaluate_market(market, home_goals, away_goals, yellow_cards=None):
    """Settle match-result, total-goal, team-goal, BTTS and card markets."""
    total = home_goals + away_goals
    outcomes = {
        "Home win": home_goals > away_goals,
        "Draw": home_goals == away_goals,
        "Away win": away_goals > home_goals,
        "Home or Draw (1X)": home_goals >= away_goals,
        "Away or Draw (X2)": away_goals >= home_goals,
        "Home or Away (12)": home_goals != away_goals,
        "Both teams to score — Yes": home_goals > 0 and away_goals > 0,
        "Both teams to score — No": home_goals == 0 or away_goals == 0
    }

    total_match = re.fullmatch(r"(Over|Under) (\d+\.5) goals", market or "")
    if total_match:
        direction, line_text = total_match.groups()
        line = float(line_text)
        outcomes[market] = total > line if direction == "Over" else total < line

    team_match = re.fullmatch(r"(Home|Away) team (Over|Under) (\d+\.5) goals", market or "")
    if team_match:
        side, direction, line_text = team_match.groups()
        goals = home_goals if side == "Home" else away_goals
        line = float(line_text)
        outcomes[market] = goals > line if direction == "Over" else goals < line

    card_match = re.fullmatch(r"(Over|Under) (\d+\.5) yellow cards", market or "")
    if card_match and yellow_cards is not None:
        direction, line_text = card_match.groups()
        line = float(line_text)
        outcomes[market] = yellow_cards > line if direction == "Over" else yellow_cards < line

    return outcomes.get(market)


def build_performance_summary(predictions):
    """Calculate hit rate and Brier score from settled predictions only."""
    won = sum(1 for item in predictions if item.get("status") == "WON")
    lost = sum(1 for item in predictions if item.get("status") == "LOST")
    void = sum(1 for item in predictions if item.get("status") == "VOID")
    pending = sum(1 for item in predictions if item.get("status") == "PENDING")
    settled = won + lost

    brier_values = []
    for item in predictions:
        if item.get("status") not in {"WON", "LOST"}:
            continue

        probability = float(item.get("probability", 0)) / 100.0
        outcome = 1.0 if item["status"] == "WON" else 0.0
        brier_values.append((probability - outcome) ** 2)

    brier_score = (
        round(sum(brier_values) / len(brier_values), 4)
        if brier_values else None
    )

    grouped = {}
    for item in predictions:
        market = item.get("market", "Other")
        group = grouped.setdefault(
            market,
            {
                "market": market,
                "total": 0,
                "settled": 0,
                "won": 0,
                "lost": 0
            }
        )
        group["total"] += 1

        if item.get("status") == "WON":
            group["settled"] += 1
            group["won"] += 1
        elif item.get("status") == "LOST":
            group["settled"] += 1
            group["lost"] += 1

    by_market = []
    for group in grouped.values():
        market_settled = group["settled"]
        group["hit_rate"] = (
            round(group["won"] / market_settled * 100, 1)
            if market_settled else None
        )
        by_market.append(group)

    by_market.sort(
        key=lambda item: (item["settled"], item["market"]),
        reverse=True
    )

    return {
        "total_predictions": len(predictions),
        "settled_predictions": settled,
        "pending": pending,
        "won": won,
        "lost": lost,
        "void": void,
        "hit_rate": (
            round(won / settled * 100, 1)
            if settled else None
        ),
        "brier_score": brier_score,
        "by_market": by_market
    }


def update_performance_tracker(new_picks, now, provider_matches):
    """Persist today's top picks, settle completed fixtures, and summarize."""
    os.makedirs("docs", exist_ok=True)

    predictions = []

    if os.path.exists(PERFORMANCE_FILE):
        try:
            with open(
                PERFORMANCE_FILE,
                "r",
                encoding="utf-8"
            ) as file:
                loaded = json.load(file)

            if isinstance(loaded, dict):
                predictions = loaded.get("predictions", [])

            if not isinstance(predictions, list):
                predictions = []

        except (OSError, json.JSONDecodeError) as error:
            print(
                f"Performance history could not be read; "
                f"starting a fresh history: {error}"
            )

    known_by_fixture = {
        str(item.get("fixture_id", "")): item
        for item in predictions
        if item.get("fixture_id") is not None
    }

    # Re-runs do not duplicate fixture IDs. If a pending fixture is
    # rescheduled, refresh its kickoff date without changing its original
    # market/probability or publication timestamp.
    for pick in new_picks:
        fixture_id = str(pick.get("fixture_id", ""))
        date = str(pick.get("kickoff", ""))[:10]

        if not fixture_id:
            continue

        existing = known_by_fixture.get(fixture_id)
        if existing:
            if existing.get("status") == "PENDING":
                existing["kickoff"] = pick.get("kickoff")
                existing["date"] = date
            continue

        record = {
            "fixture_id": fixture_id,
            "provider": "sportstatsapi",
            "date": date,
            "created_at": now.isoformat(),
            "kickoff": pick.get("kickoff"),
            "home": pick.get("home"),
            "away": pick.get("away"),
            "league": pick.get("league"),
            "market": pick.get("market"),
            "probability": pick.get("probability"),
            "expected_goals": pick.get("expected_goals"),
            "expected_yellow_cards": pick.get("expected_yellow_cards"),
            "status": "PENDING",
            "actual_score": None,
            "fixture_status": None,
            "settled_at": None
        }
        predictions.append(record)
        known_by_fixture[fixture_id] = record

    # Settle from the single paginated batch feed; legacy IDs are matched by date and teams.
    pending = sorted(
        [item for item in predictions if item.get("status") == "PENDING"],
        key=lambda item: item.get("kickoff") or ""
    )
    matched_results = 0
    for item in pending:
        result = match_result_for_prediction(item, provider_matches, now)
        if not result:
            continue
        matched_results += 1
        fixture_status = result.get("status", "")
        status_code = result.get("status_code", "")
        item["fixture_status"] = fixture_status
        if (fixture_status in VOID_FIXTURE_STATUSES
                or status_code in {"cancelled", "postponed", "abandoned", "walkover"}):
            item["status"] = "VOID"
            item["settled_at"] = now.isoformat()
            continue
        # Preserve the existing rule: only regular-time FT results settle.
        if fixture_status not in FINAL_FIXTURE_STATUSES:
            continue
        home_goals = result.get("home_goals")
        away_goals = result.get("away_goals")
        if not isinstance(home_goals, int) or not isinstance(away_goals, int):
            continue

        outcome = evaluate_market(
            item.get("market", ""),
            home_goals,
            away_goals,
            result.get("yellow_cards")
        )

        if outcome is None:
            # Keep a card prediction pending if the result provider does not
            # expose a complete event timeline; never convert missing data to VOID.
            if "yellow cards" in str(item.get("market", "")).lower():
                continue
            item["status"] = "VOID"
        else:
            item["status"] = "WON" if outcome else "LOST"

        item["actual_score"] = {
            "home": home_goals,
            "away": away_goals
        }
        if result.get("yellow_cards") is not None:
            item["actual_yellow_cards"] = result.get("yellow_cards")
        item["settled_at"] = now.isoformat()

    predictions.sort(
        key=lambda item: (
            item.get("created_at", ""),
            str(item.get("fixture_id", ""))
        ),
        reverse=True
    )

    summary = build_performance_summary(predictions)
    tracker = {
        "updated_at": now.isoformat(),
        "summary": summary,
        "predictions": predictions
    }

    with open(
        PERFORMANCE_FILE,
        "w",
        encoding="utf-8"
    ) as file:
        json.dump(
            tracker,
            file,
            indent=2,
            ensure_ascii=False
        )

    print("")
    print("PERFORMANCE TRACKER")
    print(f"Predictions recorded: {summary['total_predictions']}")
    print(f"Settled: {summary['settled_predictions']}")
    print(f"Won: {summary['won']} | Lost: {summary['lost']}")
    print(f"Pending: {summary['pending']} | Void: {summary['void']}")
    print(f"Actual hit rate: {summary['hit_rate']}")
    print(f"Brier score: {summary['brier_score']}")
    print(f"Pending predictions matched to provider feed: {matched_results}")

    return tracker

def get_market_calibration():
    """
    Build a conservative, market-specific adjustment from prior settled picks.
    Only markets with at least 30 settled results are calibrated.
    """
    try:
        with open(PERFORMANCE_FILE, "r", encoding="utf-8") as file:
            history = json.load(file)
        predictions = history.get("predictions", []) if isinstance(history, dict) else []
    except (OSError, json.JSONDecodeError):
        predictions = []

    calibration = {}
    supported_markets = {item.get("market") for item in predictions if item.get("market")}
    for market in supported_markets:
        settled = [
            item for item in predictions
            if item.get("market") == market
            and item.get("status") in {"WON", "LOST"}
        ]
        if len(settled) >= 10:
            wins = sum(item.get("status") == "WON" for item in settled)
            calibration[market] = {
                "hit_rate": wins / len(settled),
                "sample": len(settled)
            }
    print("Historical market calibration: " + str({
        key: {"hit_rate": round(value["hit_rate"] * 100, 1), "sample": value["sample"]}
        for key, value in calibration.items()
    }))
    return calibration


# ============================================================
# PITCHAPI YELLOW-CARD HISTORY
# ============================================================

def fetch_pitchapi_history_matches(now, days=120):
    """Load played PitchAPI matches within the free current/previous-season window."""
    api_key = os.getenv("PITCHAPI_KEY", "").strip()
    if not api_key:
        print("PitchAPI card history unavailable: PITCHAPI_KEY is not configured.")
        return []

    from datetime import timedelta
    matches_by_id = {}
    today_utc = now.astimezone(ZoneInfo("UTC")).date()
    for offset in range(1, min(days, 30) + 1):
        day = (today_utc - timedelta(days=offset)).isoformat()
        try:
            response = requests.get(
                f"https://api.pitchapi.dev/v1/date/{day}",
                headers={"X-API-KEY": api_key},
                timeout=30
            )
            if response.status_code == 403:
                print(f"PitchAPI history window reached at {day}; stopping date scan.")
                break
            response.raise_for_status()
            body = response.json()
            if body.get("error"):
                print(f"PitchAPI history warning for {day}: {body['error']}")
                continue
            day_matches = (body.get("data") or {}).get("matches") or []
            for match in day_matches:
                match_id = match.get("id")
                if match_id:
                    matches_by_id[str(match_id)] = match
        except requests.RequestException as error:
            print(f"PitchAPI history request failed for {day}: {error}")
            continue

    matches = list(matches_by_id.values())
    print(f"PitchAPI historical matches available for card analysis: {len(matches)}")
    return matches


def pitchapi_match_to_sportstats(match, yellow_cards_total=None):
    """Adapt a PitchAPI result to the tracker matching/settlement shape."""
    home = match.get("home_team") or {}
    away = match.get("away_team") or {}
    status = str(match.get("status") or "").strip().lower()
    finished = status in {"finished", "ft", "after_extra_time", "after_penalties", "aet", "pen"}
    kickoff = match.get("time_utc") or match.get("kickoff") or match.get("date") or ""
    return {
        "id": match.get("id"),
        "start_at": kickoff,
        "status": "FT" if finished else status.upper(),
        "status_code": "finished" if finished else status,
        "home_team": {"name": home.get("name") or home.get("display_name"), "score": match.get("score_home")},
        "away_team": {"name": away.get("name") or away.get("display_name"), "score": match.get("score_away")},
        "league_name": (match.get("league") or {}).get("name") or match.get("league_name") or "Competition",
        "yellow_cards_total": yellow_cards_total
    }


def build_pitchapi_card_forms(fixtures, now, history=None):
    """Use the last ten complete event timelines per team; omit incomplete samples."""
    api_key = os.getenv("PITCHAPI_KEY", "").strip()
    if not api_key:
        return {}

    targets = {}
    for fixture in fixtures:
        for side in ("home", "away"):
            name = fixture.get("teams", {}).get(side, {}).get("name", "")
            if name:
                targets[normalize(name)] = name
    if not targets:
        return {}

    history = history if history is not None else fetch_pitchapi_history_matches(now)
    histories = {key: [] for key in targets}
    for match in history:
        home = (match.get("home_team") or {}).get("name") or (match.get("home_team") or {}).get("display_name") or ""
        away = (match.get("away_team") or {}).get("name") or (match.get("away_team") or {}).get("display_name") or ""
        match_date = str(match.get("date") or match.get("time_utc") or match.get("kickoff") or "")[:10]
        status = str(match.get("status") or "").lower()
        if status not in {"finished", "ft", "after_extra_time", "after_penalties", "aet", "pen"}:
            continue
        if not match_date or not isinstance(match.get("score_home"), int) or not isinstance(match.get("score_away"), int):
            continue
        for key, target in targets.items():
            if team_similarity(target, home) >= 0.90 or team_similarity(target, away) >= 0.90:
                histories[key].append(match)

    event_cache = {}
    result = {}
    max_event_requests = 120
    for key, target in targets.items():
        candidates = sorted(
            histories.get(key, []),
            key=lambda item: str(item.get("date") or item.get("time_utc") or item.get("kickoff") or ""),
            reverse=True
        )[:REQUIRED_FORM_MATCHES]
        card_counts = []
        for match in candidates:
            match_id = match.get("id")
            if not match_id:
                continue
            if match_id not in event_cache and len(event_cache) >= max_event_requests:
                continue
            if match_id not in event_cache:
                try:
                    response = requests.get(
                        f"https://api.pitchapi.dev/v1/matches/{match_id}/events",
                        headers={"X-API-KEY": api_key},
                        timeout=30
                    )
                    response.raise_for_status()
                    body = response.json()
                    data = body.get("data") or {}
                    events = data.get("events")
                    if not isinstance(events, list):
                        event_cache[match_id] = None
                    else:
                        event_cache[match_id] = events
                except (requests.RequestException, ValueError) as error:
                    print(f"PitchAPI card events unavailable for match {match_id}: {error}")
                    event_cache[match_id] = None
            events = event_cache[match_id]
            if events is None:
                continue

            home = match.get("home_team") or {}
            away = match.get("away_team") or {}
            home_name = home.get("name") or home.get("display_name") or ""
            away_name = away.get("name") or away.get("display_name") or ""
            if team_similarity(target, home_name) >= 0.90:
                team_id = home.get("id")
            elif team_similarity(target, away_name) >= 0.90:
                team_id = away.get("id")
            else:
                continue
            yellow_count = 0
            for event in events:
                event_type = normalize(event.get("event_type") or event.get("type") or "")
                if "yellow" in event_type and "second" not in event_type and "red" not in event_type:
                    event_team_id = event.get("team_id")
                    if event_team_id is None:
                        event_team_id = (event.get("team") or {}).get("id")
                    # Missing team attribution is not enough to infer which side
                    # received a card; omit it rather than double-counting.
                    if team_id is not None and event_team_id is not None and str(event_team_id) == str(team_id):
                        yellow_count += 1
            card_counts.append(yellow_count)

        if len(card_counts) == REQUIRED_FORM_MATCHES:
            result[key] = {
                "matches": len(card_counts),
                "average_yellow_cards": sum(card_counts) / len(card_counts),
                "recent_yellow_cards": card_counts
            }

    print(f"Teams with complete ten-match yellow-card samples: {len(result)} / {len(targets)}")
    return result


def calculate_yellow_card_probabilities(expected_cards):
    """Poisson approximation for total yellow cards; red cards/second yellows excluded."""
    probabilities = [poisson(max(0.1, expected_cards), count) for count in range(21)]
    markets = {}
    for line in (2.5, 3.5, 4.5, 5.5):
        under = sum(probabilities[:int(line + 0.5)])
        markets[f"Under {line} yellow cards"] = under
        markets[f"Over {line} yellow cards"] = max(0.0, 1.0 - under)
    return markets


# ============================================================
# MAIN ANALYSIS
# ============================================================

def main():

    now = datetime.now(
        ZoneInfo(TIMEZONE)
    )

    date = now.strftime("%Y-%m-%d")

    print("")
    print("=" * 60)
    print("BONAFIDE AI FOOTBALL ANALYSIS")
    print(f"Date: {date}")
    print("=" * 60)

    print("Downloading fixtures and recent results from SportStatsAPI...")
    from datetime import timedelta
    date_from = (now.date() - timedelta(days=3)).isoformat()
    date_to = (now.date() + timedelta(days=1)).isoformat()
    provider_matches = fetch_sportstats_matches(date_from, date_to)
    sportstats_fixtures = get_today_fixtures(date, provider_matches)
    pitchapi_fixtures = fetch_pitchapi_today_fixtures(date)
    fixtures = merge_fixture_sources(sportstats_fixtures, pitchapi_fixtures)
    pitchapi_history_matches = fetch_pitchapi_history_matches(now, days=30)
    pitchapi_card_forms = build_pitchapi_card_forms(
        fixtures, now, history=pitchapi_history_matches
    )

    # PitchAPI history also provides a secondary matching feed for older picks.
    pitchapi_result_matches = [
        pitchapi_match_to_sportstats(match)
        for match in pitchapi_history_matches
    ]
    provider_matches_for_tracker = provider_matches + pitchapi_result_matches

    print(
        f"Fixture sources: SportStatsAPI={len(sportstats_fixtures)}, "
        f"PitchAPI={len(pitchapi_fixtures)}, unique combined={len(fixtures)}"
    )
    print(
        f"Upcoming fixtures found: {len(fixtures)}"
    )

    competitions = load_league_index()

    results_by_folder = load_results(
        competitions
    )

    country_pool, global_pool = build_history_pools(
        results_by_folder
    )

    # --------------------------------------------------------
    # DIAGNOSTICS
    # --------------------------------------------------------

    diagnostic = {
        "competition_exact_matches": 0,
        "competition_fuzzy_matches": 0,
        "competition_not_matched": 0,
        "competition_ambiguous": 0,
        "home_team_not_matched": 0,
        "away_team_not_matched": 0,
        "home_team_insufficient_matches": 0,
        "away_team_insufficient_matches": 0,
        "country_history_used": 0,
        "global_history_used": 0,
        "fixtures_analyzed": 0,
        "youth_fixtures_excluded": 0,
        "unexpected_errors": 0
    }

    examples = {
        "competition": [],
        "team": [],
        "insufficient": [],
        "other": []
    }

    def record_example(category, message):

        if category in examples:

            if len(examples[category]) < 8:
                examples[category].append(message)

    picks = []
    market_calibration = get_market_calibration()

    youth_fixtures = [
        fixture for fixture in fixtures
        if is_restricted_youth_competition(
            (fixture.get("league") or {}).get("name", "")
        )
    ]
    eligible_fixtures = [
        fixture for fixture in fixtures
        if not is_restricted_youth_competition(
            (fixture.get("league") or {}).get("name", "")
        )
    ]
    diagnostic["youth_fixtures_excluded"] = len(youth_fixtures)

    fixtures_skipped = len(fixtures) - min(len(eligible_fixtures), MAX_FIXTURES)
    teams_checked = set()

    form_cache = {}

    fixtures_to_analyze = eligible_fixtures[:MAX_FIXTURES]

    print("")
    print("Starting cross-competition analysis...")
    print("Ignoring all Under-21 and Under-23 competitions...")
    print(f"Excluded youth fixtures: {len(youth_fixtures)}")
    print("Using recent form from all eligible competitions...")

    for fixture in fixtures_to_analyze:

        try:

            league = fixture.get("league", {})

            home = fixture.get("teams", {}).get("home", {})
            away = fixture.get("teams", {}).get("away", {})

            home_name = home.get("name", "Unknown")
            away_name = away.get("name", "Unknown")

            kickoff = fixture.get(
                "fixture", {}
            ).get("date", "")

            fixture_date = kickoff[:10]

            competition, competition_status = find_competition(
                league,
                competitions
            )

            if competition_status == "EXACT":
                diagnostic["competition_exact_matches"] += 1

            elif competition_status == "FUZZY":
                diagnostic["competition_fuzzy_matches"] += 1

            else:

                diagnostic["competition_not_matched"] += 1

                if competition_status.startswith("AMBIGUOUS"):
                    diagnostic["competition_ambiguous"] += 1

                record_example(
                    "competition",
                    (
                        f"{competition_status}: "
                        f"{league.get('name')} | "
                        f"{league.get('country')} | "
                        f"{home_name} vs {away_name}"
                    )
                )

            # Competition matching is now informational.
            # Team history is gathered across competitions.

            country = league.get("country", "")

            home_key = (
                normalize(home_name),
                normalize(country),
                fixture_date
            )

            away_key = (
                normalize(away_name),
                normalize(country),
                fixture_date
            )

            if home_key not in form_cache:

                form_cache[home_key] = get_team_form(
                    home_name,
                    country,
                    fixture_date,
                    country_pool,
                    global_pool
                )

            if away_key not in form_cache:

                form_cache[away_key] = get_team_form(
                    away_name,
                    country,
                    fixture_date,
                    country_pool,
                    global_pool
                )

            (
                home_form,
                home_status,
                home_source
            ) = form_cache[home_key]

            (
                away_form,
                away_status,
                away_source
            ) = form_cache[away_key]

            # Home team diagnostics.
            if not home_form:

                if "ONLY_" in home_status:

                    diagnostic["home_team_insufficient_matches"] += 1

                    record_example(
                        "insufficient",
                        (
                            f"HOME: {home_name} | "
                            f"{home_status}"
                        )
                    )

                else:

                    diagnostic["home_team_not_matched"] += 1

                    record_example(
                        "team",
                        (
                            f"HOME: {home_name} | "
                            f"{home_status}"
                        )
                    )

            # Away team diagnostics.
            if not away_form:

                if "ONLY_" in away_status:

                    diagnostic["away_team_insufficient_matches"] += 1

                    record_example(
                        "insufficient",
                        (
                            f"AWAY: {away_name} | "
                            f"{away_status}"
                        )
                    )

                else:

                    diagnostic["away_team_not_matched"] += 1

                    record_example(
                        "team",
                        (
                            f"AWAY: {away_name} | "
                            f"{away_status}"
                        )
                    )

            if not home_form or not away_form:

                fixtures_skipped += 1
                continue

            if home_source == "COUNTRY" and away_source == "COUNTRY":
                diagnostic["country_history_used"] += 1

            else:
                diagnostic["global_history_used"] += 1

            teams_checked.add(home_key)
            teams_checked.add(away_key)

            # Original expected goals formula preserved.

            home_xg = max(
                0.2,
                min(
                    4.0,
                    0.60 * home_form["gf"]
                    + 0.40 * away_form["ga"]
                )
            )

            away_xg = max(
                0.2,
                min(
                    4.0,
                    0.60 * away_form["gf"]
                    + 0.40 * home_form["ga"]
                )
            )

            probabilities = calculate_probabilities(home_xg, away_xg)
            expected_yellow_cards = None
            home_card_form = pitchapi_card_forms.get(normalize(home_name))
            away_card_form = pitchapi_card_forms.get(normalize(away_name))
            if home_card_form and away_card_form:
                expected_yellow_cards = (
                    home_card_form["average_yellow_cards"]
                    + away_card_form["average_yellow_cards"]
                )
                probabilities.update(calculate_yellow_card_probabilities(expected_yellow_cards))

            diagnostic["fixtures_analyzed"] += 1

            # Compare every supported market on the same probability scale.
            # Card markets enter only when both teams have ten complete event samples.
            eligible_markets = []
            for market_name, raw_probability in probabilities.items():
                market_history = market_calibration.get(market_name)
                if market_history and market_history["sample"] >= 30:
                    # Keep the model dominant; small empirical samples must not
                    # overwhelm the underlying estimate.
                    probability = (
                        0.80 * raw_probability
                        + 0.20 * market_history["hit_rate"]
                    )
                    calibration_sample = market_history["sample"]
                else:
                    probability = raw_probability
                    calibration_sample = market_history["sample"] if market_history else 0
                if probability * 100 < MIN_PROBABILITY:
                    continue
                eligible_markets.append({
                    "market": market_name,
                    "raw_probability": raw_probability,
                    "probability": probability,
                    "calibration_sample": calibration_sample
                })

            if not eligible_markets:
                continue

            selected = max(
                eligible_markets,
                key=lambda item: (item["probability"], item["raw_probability"])
            )
            market = selected["market"]
            probability_percent = selected["probability"] * 100
            raw_probability_percent = selected["raw_probability"] * 100
            calibration_sample = selected["calibration_sample"]

            picks.append({
                "fixture_id": fixture["fixture"]["id"],
                "home": home_name,
                "away": away_name,
                "league": league.get("name", "Competition"),
                "country": country,
                "kickoff": kickoff,
                "market": market,
                "probability": round(probability_percent, 1),
                "raw_model_probability": round(raw_probability_percent, 1),
                "calibration_sample": calibration_sample,
                "odds": "Not available",
                "all_probabilities": {
                    key: round(value * 100, 1)
                    for key, value in probabilities.items()
                },
                "expected_goals": {
                    "home": round(home_xg, 2),
                    "away": round(away_xg, 2)
                },
                "expected_yellow_cards": (
                    round(expected_yellow_cards, 2)
                    if expected_yellow_cards is not None
                    else None
                ),
                "yellow_card_form": {
                    "home": home_card_form,
                    "away": away_card_form
                } if expected_yellow_cards is not None else None,
                "data_quality": (
                    "Last ten completed matches across available competitions; "
                    + ("market estimate adjusted using settled history"
                       if calibration_sample else "Poisson estimate; no settled calibration sample yet")
                ),
                "form_source": {
                    "home": home_source,
                    "away": away_source
                },
                "recent_form": {
                    "home": home_form["matches"],
                    "away": away_form["matches"]
                },
                "reason": (
                    "Estimated using each team's last ten completed matches. "
                    f"Expected goals: {home_xg:.2f} - {away_xg:.2f}. "
                    + (f"Adjusted using {calibration_sample} prior settled predictions for {market}."
                       if calibration_sample else f"Based on the Poisson estimate for {market}; historical calibration is not yet available.")
                )
            })
        except Exception as error:

            fixtures_skipped += 1
            diagnostic["unexpected_errors"] += 1

            record_example(
                "other",
                f"UNEXPECTED ERROR: {error}"
            )

    # --------------------------------------------------------
    # DIAGNOSTIC REPORT
    # --------------------------------------------------------

    print("")
    print("=" * 60)
    print("BONAFIDE AI DIAGNOSTIC REPORT")
    print("=" * 60)

    for reason, count in diagnostic.items():

        print(
            f"{reason}: {count}"
        )

    for category, title in [
        ("competition", "COMPETITION MATCHING EXAMPLES"),
        ("team", "TEAM MATCHING EXAMPLES"),
        ("insufficient", "INSUFFICIENT HISTORY EXAMPLES"),
        ("other", "OTHER ERRORS")
    ]:

        print("")
        print(title)

        if examples[category]:

            for example in examples[category]:
                print(f"- {example}")

        else:
            print("None recorded.")

    print("=" * 60)

    # --------------------------------------------------------
    # RANK THE FIFTEEN MOST RELIABLE PICKS
    # --------------------------------------------------------

    picks.sort(
        key=lambda item: (item["probability"], item["raw_model_probability"]),
        reverse=True
    )

    # One best market per fixture is selected above; keep up to fifteen strongest
    # distinct matches and never pad the list with weak alternatives.
    picks = picks[:15]

    # Save and update the persistent performance history.
    performance_tracker = update_performance_tracker(
        picks, now, provider_matches_for_tracker
    )

    # --------------------------------------------------------
    # DASHBOARD DATA
    # --------------------------------------------------------

    payload = {

        "generated_at": now.isoformat(),

        "data_source": {"name": "SportStatsAPI + PitchAPI fixtures; open-matchday historical results", "url": SPORTSTATS_ATTRIBUTION_URL},

        "date": date,

        "timezone": TIMEZONE,

        "fixtures_found": len(fixtures),

        "fixtures": [
            {
                "home": item.get("teams", {}).get("home", {}).get("name", "Unknown"),
                "away": item.get("teams", {}).get("away", {}).get("name", "Unknown"),
                "league": item.get("league", {}).get("name", "Competition"),
                "kickoff": item.get("fixture", {}).get("date", ""),
                "status": item.get("fixture", {}).get("status", {}).get("short", "NS")
            }
            for item in fixtures
        ],

        "fixtures_analyzed": diagnostic["fixtures_analyzed"],

        "teams_form_checked": len(teams_checked),

        "teams_checked": len(teams_checked),

        "fixtures_skipped": fixtures_skipped,

        "picks": picks,

        "diagnostics": diagnostic,

        "diagnostic_examples": examples,

        "notice": (
            "Selections compare match result, double chance, full-time goals, team goals, BTTS and eligible yellow-card markets without an UNDER priority bonus. "
            "Goal probabilities use each team's last ten completed matches. Yellow-card probabilities are shown only when PitchAPI supplies complete event data for the last ten matches for both teams. "
            "Historical calibration is used conservatively only after 30 settled examples for that market. These estimates are not guarantees; odds are not supplied. "
            "Fixtures are combined from SportStatsAPI and PitchAPI; goal history comes from open-matchday and card history from PitchAPI events."
        )
    }

    os.makedirs(
        "docs",
        exist_ok=True
    )

    with open(
        OUTPUT_FILE,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            payload,
            file,
            indent=2,
            ensure_ascii=False
        )

    # --------------------------------------------------------
    # FINAL SUMMARY
    # --------------------------------------------------------

    print("")
    print("=" * 60)
    print("BONAFIDE AI ANALYSIS COMPLETE")
    print("=" * 60)

    print(f"Fixtures found: {len(fixtures)}")
    print(
        f"Fixtures analyzed: {diagnostic['fixtures_analyzed']}"
    )
    print(f"Teams checked: {len(teams_checked)}")
    print(f"Fixtures skipped: {fixtures_skipped}")
    print(f"Strong picks published: {len(picks)}")

    print(f"Dashboard data saved to: {OUTPUT_FILE}")

    print("=" * 60)


if __name__ == "__main__":
    main()
