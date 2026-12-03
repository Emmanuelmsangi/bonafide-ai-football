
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
# BONAFIDE AI - FOOTBALL PREDICTION SYSTEM
# IMPROVED COMPETITION AND TEAM MATCHING
# ============================================================

API_URL = "https://v3.football.api-sports.io"
API_KEY = os.getenv("APISPORTS_KEY", "").strip()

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

HEADERS = {
    "User-Agent": "BONAFIDE-AI-Football-Predictor/1.0"
}

# Generic names are not safe to match by themselves.
# More specific names may still be matched using country
# and a unique, high-confidence competition match.
GENERIC_COMPETITIONS = {
    "cup",
    "league",
    "division",
    "divisions"
}

# Removed only when comparing team names.
# Original team names are preserved in dashboard output.
CLUB_WORDS = {
    "fc", "cf", "sc", "afc", "ac", "as",
    "fk", "kf", "sk", "sv", "club",
    "football", "soccer"
}


# ============================================================
# HTTP DOWNLOAD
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
# API-FOOTBALL
# ============================================================

def get_today_fixtures(date):

    if not API_KEY:
        raise RuntimeError(
            "APISPORTS_KEY is missing. "
            "Check GitHub Settings > Secrets and variables > Actions."
        )

    response = requests.get(
        f"{API_URL}/fixtures",
        headers={"x-apisports-key": API_KEY},
        params={
            "date": date,
            "timezone": TIMEZONE
        },
        timeout=45
    )

    response.raise_for_status()

    data = response.json()

    if data.get("errors"):
        raise RuntimeError(
            f"API-Football error: {data['errors']}"
        )

    fixtures = data.get("response", [])

    return [
        fixture
        for fixture in fixtures
        if fixture.get("fixture", {})
        .get("status", {})
        .get("short") in {"NS", "TBD"}
    ]


# ============================================================
# TEXT NORMALIZATION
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


def competition_similarity(first, second):

    first_normalized = normalize(first)
    second_normalized = normalize(second)

    if not first_normalized or not second_normalized:
        return 0.0

    if first_normalized == second_normalized:
        return 1.0

    sequence_score = difflib.SequenceMatcher(
        None,
        first_normalized,
        second_normalized
    ).ratio()

    token_score = token_similarity(
        first_normalized,
        second_normalized
    )

    first_tokens = set(first_normalized.split())
    second_tokens = set(second_normalized.split())

    containment_score = 0.0

    # A shorter competition name can be contained in a
    # longer name, for example "Super League" and
    # "Uzbekistan Super League".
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

    unique = {}

    for competition in competitions:
        unique[competition["folder"]] = competition

    competitions = list(unique.values())

    print(
        f"Competition index loaded: {len(competitions)} competitions."
    )

    if not competitions:

        print(response.text[:1500])

        raise RuntimeError(
            "No competitions were found in LEAGUE_INDEX.md."
        )

    return competitions


# ============================================================
# DOWNLOAD AND READ COMPLETED MATCH RESULTS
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

        print(f"Results files discovered: {len(files)}")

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

                    text = io.TextIOWrapper(
                        file,
                        encoding="utf-8-sig",
                        newline=""
                    )

                    reader = csv.DictReader(text)

                    for row in reader:

                        home = row.get("home")
                        away = row.get("away")
                        date = row.get("date")

                        try:
                            home_goals = int(
                                row.get("ft_home", "")
                            )

                            away_goals = int(
                                row.get("ft_away", "")
                            )

                        except (TypeError, ValueError):
                            continue

                        if not home or not away or not date:
                            continue

                        rows.append({
                            "date": date,
                            "home": home.strip(),
                            "away": away.strip(),
                            "home_goals": home_goals,
                            "away_goals": away_goals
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
# IMPROVED COMPETITION MATCHING
# ============================================================

def find_competition(api_league, competitions):

    league_name = api_league.get("name", "")

    country_name = normalize(
        api_league.get("country", "")
    )

    # First attempt: exact league and country.
    exact_matches = [
        competition
        for competition in competitions
        if normalize(competition["league"])
        == normalize(league_name)
        and normalize(competition["country"])
        == country_name
    ]

    if len(exact_matches) == 1:
        return exact_matches[0], "EXACT"

    if len(exact_matches) > 1:
        return None, "AMBIGUOUS_EXACT"

    # A single generic word such as "Cup" is not enough
    # information to identify a competition safely.
    if normalize(league_name) in GENERIC_COMPETITIONS:
        return None, "GENERIC_COMPETITION_NAME"

    # Fuzzy matches must be from the same country.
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

    # Require a strong match.
    if best_score < 0.78:
        return None, "NO_CONFIDENT_COMPETITION_MATCH"

    # Reject uncertain matches where two candidates
    # have almost the same score.
    if (
        len(scored) > 1
        and best_score - second_score < 0.08
    ):
        return None, "AMBIGUOUS_FUZZY_MATCH"

    return best_competition, "FUZZY"


def competition_suggestions(api_league, competitions, limit=3):

    league_name = api_league.get("name", "")

    country_name = normalize(
        api_league.get("country", "")
    )

    same_country = [
        competition
        for competition in competitions
        if normalize(competition["country"]) == country_name
    ]

    scored = []

    for competition in same_country:

        score = competition_similarity(
            league_name,
            competition["league"]
        )

        scored.append((
            score,
            competition["league"]
        ))

    scored.sort(
        key=lambda item: item[0],
        reverse=True
    )

    return [
        f"{name} ({score:.2f})"
        for score, name in scored[:limit]
    ]


# ============================================================
# IMPROVED TEAM NAME MATCHING
# ============================================================

def find_team_name(team_name, rows):

    target = team_compare_name(team_name)

    available = set()

    for row in rows:
        available.add(row["home"])
        available.add(row["away"])

    # Exact comparison after removing common club words.
    exact = [
        name
        for name in available
        if team_compare_name(name) == target
    ]

    if len(exact) == 1:
        return exact[0], "EXACT"

    if len(exact) > 1:
        return None, "AMBIGUOUS_EXACT_TEAM"

    scores = []

    for name in available:

        candidate = team_compare_name(name)

        if not candidate or not target:
            continue

        sequence_score = difflib.SequenceMatcher(
            None,
            target,
            candidate
        ).ratio()

        token_score = token_similarity(
            target,
            candidate
        )

        score = max(
            sequence_score,
            token_score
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

    # Do not accept weak team-name matches.
    if best_score < 0.86:
        return None, "TEAM_NOT_FOUND"

    # Reject close alternatives instead of guessing.
    if (
        len(scores) > 1
        and best_score - second_score < 0.04
    ):
        return None, "AMBIGUOUS_TEAM_MATCH"

    return best_name, "FUZZY"


# ============================================================
# TEAM FORM
# ============================================================

def team_form_debug(team_name, rows, cutoff_date):

    matched_name, match_status = find_team_name(
        team_name,
        rows
    )

    if not matched_name:
        return None, match_status

    team_key = normalize(matched_name)

    matches = []

    for row in rows:

        if row["date"] > cutoff_date:
            continue

        home_key = normalize(row["home"])
        away_key = normalize(row["away"])

        if home_key == team_key:

            matches.append({
                "date": row["date"],
                "gf": row["home_goals"],
                "ga": row["away_goals"]
            })

        elif away_key == team_key:

            matches.append({
                "date": row["date"],
                "gf": row["away_goals"],
                "ga": row["home_goals"]
            })

    matches.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    matches = matches[:5]

    if len(matches) < 5:
        return None, f"ONLY_{len(matches)}_MATCHES_FOUND"

    goals_for = sum(
        match["gf"]
        for match in matches
    )

    goals_against = sum(
        match["ga"]
        for match in matches
    )

    return {
        "gf": goals_for / 5,
        "ga": goals_against / 5,
        "played": 5,
        "matches": matches,
        "matched_name": matched_name
    }, match_status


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

    home_probs = [
        poisson(home_xg, goals)
        for goals in range(11)
    ]

    away_probs = [
        poisson(away_xg, goals)
        for goals in range(11)
    ]

    home_win = 0.0
    draw = 0.0
    away_win = 0.0

    over15 = 0.0
    over25 = 0.0
    over35 = 0.0

    btts_yes = 0.0

    for home_goals in range(11):

        for away_goals in range(11):

            probability = (
                home_probs[home_goals]
                * away_probs[away_goals]
            )

            total_goals = home_goals + away_goals

            if home_goals > away_goals:
                home_win += probability

            elif home_goals == away_goals:
                draw += probability

            else:
                away_win += probability

            if total_goals >= 2:
                over15 += probability

            if total_goals >= 3:
                over25 += probability

            if total_goals >= 4:
                over35 += probability

            if home_goals > 0 and away_goals > 0:
                btts_yes += probability

    return {
        "Home win": home_win,
        "Draw": draw,
        "Away win": away_win,
        "Home or Draw (1X)": home_win + draw,
        "Away or Draw (X2)": away_win + draw,
        "Over 1.5 goals": over15,
        "Under 3.5 goals": 1 - over35,
        "Over 2.5 goals": over25,
        "Under 2.5 goals": 1 - over25,
        "Both teams to score — Yes": btts_yes,
        "Both teams to score — No": 1 - btts_yes
    }


# ============================================================
# MAIN ANALYSIS
# ============================================================

def main():

    now = datetime.now(
        ZoneInfo(TIMEZONE)
    )

    date = now.strftime("%Y-%m-%d")

    print("")
    print("=" * 55)
    print("BONAFIDE AI FOOTBALL ANALYSIS")
    print(f"Date: {date}")
    print("=" * 55)

    print("Downloading today's fixtures...")

    fixtures = get_today_fixtures(date)

    print(
        f"Upcoming fixtures found: {len(fixtures)}"
    )

    competitions = load_league_index()

    results_by_folder = load_results(
        competitions
    )

    # --------------------------------------------------------
    # DIAGNOSTIC COUNTERS
    # --------------------------------------------------------

    diagnostic = {
        "competition_exact_matches": 0,
        "competition_fuzzy_matches": 0,
        "competition_not_matched": 0,
        "competition_ambiguous": 0,
        "no_results_for_competition": 0,
        "home_team_not_matched": 0,
        "away_team_not_matched": 0,
        "home_team_insufficient_matches": 0,
        "away_team_insufficient_matches": 0,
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

    fixtures_analyzed = 0
    fixtures_skipped = 0

    teams_checked = set()

    form_cache = {}

    fixtures_to_analyze = fixtures[:MAX_FIXTURES]

    print("")
    print("Starting fixture analysis...")
    print("Improved matching and diagnostics enabled...")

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

            if not competition:

                diagnostic["competition_not_matched"] += 1

                if competition_status.startswith("AMBIGUOUS"):
                    diagnostic["competition_ambiguous"] += 1

                suggestions = competition_suggestions(
                    league,
                    competitions
                )

                record_example(
                    "competition",
                    (
                        f"{competition_status}: "
                        f"{league.get('name')} | "
                        f"{league.get('country')} | "
                        f"{home_name} vs {away_name} | "
                        f"Suggestions: "
                        f"{', '.join(suggestions) or 'None'}"
                    )
                )

                fixtures_skipped += 1
                continue

            if competition_status == "EXACT":
                diagnostic["competition_exact_matches"] += 1

            elif competition_status == "FUZZY":
                diagnostic["competition_fuzzy_matches"] += 1

            folder = competition["folder"]

            rows = results_by_folder.get(folder)

            if not rows:

                diagnostic["no_results_for_competition"] += 1

                record_example(
                    "competition",
                    (
                        f"NO HISTORICAL RESULTS: "
                        f"{competition['league']} | "
                        f"{folder} | "
                        f"{home_name} vs {away_name}"
                    )
                )

                fixtures_skipped += 1
                continue

            home_key = (
                folder,
                normalize(home_name),
                fixture_date
            )

            away_key = (
                folder,
                normalize(away_name),
                fixture_date
            )

            if home_key not in form_cache:

                form_cache[home_key] = team_form_debug(
                    home_name,
                    rows,
                    fixture_date
                )

            if away_key not in form_cache:

                form_cache[away_key] = team_form_debug(
                    away_name,
                    rows,
                    fixture_date
                )

            home_form, home_status = form_cache[home_key]
            away_form, away_status = form_cache[away_key]

            if not home_form:

                if home_status.startswith("ONLY_"):

                    diagnostic["home_team_insufficient_matches"] += 1

                    record_example(
                        "insufficient",
                        (
                            f"HOME TEAM: {home_name} | "
                            f"{competition['league']} | "
                            f"{home_status}"
                        )
                    )

                else:

                    diagnostic["home_team_not_matched"] += 1

                    record_example(
                        "team",
                        (
                            f"HOME TEAM: {home_name} | "
                            f"{competition['league']} | "
                            f"{home_status}"
                        )
                    )

            if not away_form:

                if away_status.startswith("ONLY_"):

                    diagnostic["away_team_insufficient_matches"] += 1

                    record_example(
                        "insufficient",
                        (
                            f"AWAY TEAM: {away_name} | "
                            f"{competition['league']} | "
                            f"{away_status}"
                        )
                    )

                else:

                    diagnostic["away_team_not_matched"] += 1

                    record_example(
                        "team",
                        (
                            f"AWAY TEAM: {away_name} | "
                            f"{competition['league']} | "
                            f"{away_status}"
                        )
                    )

            if not home_form or not away_form:

                fixtures_skipped += 1
                continue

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

            probabilities = calculate_probabilities(
                home_xg,
                away_xg
            )

            fixtures_analyzed += 1

            market, probability = max(
                probabilities.items(),
                key=lambda item: item[1]
            )

            probability_percent = probability * 100

            if probability_percent < MIN_PROBABILITY:
                continue

            picks.append({

                "fixture_id": fixture["fixture"]["id"],

                "home": home_name,
                "away": away_name,

                "league": league.get(
                    "name",
                    "Competition"
                ),

                "country": league.get(
                    "country",
                    ""
                ),

                "kickoff": kickoff,

                "market": market,

                "probability": round(
                    probability_percent,
                    1
                ),

                "odds": "Not available",

                "all_probabilities": {
                    key: round(value * 100, 1)
                    for key, value in probabilities.items()
                },

                "expected_goals": {
                    "home": round(home_xg, 2),
                    "away": round(away_xg, 2)
                },

                "data_quality": (
                    "Both teams' last five completed matches"
                ),

                "reason": (
                    "Estimated using the teams' recent "
                    "goals scored and conceded. "
                    f"Expected goals: "
                    f"{home_xg:.2f} - {away_xg:.2f}."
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
    # PRINT DIAGNOSTIC REPORT
    # --------------------------------------------------------

    print("")
    print("=" * 55)
    print("BONAFIDE AI DIAGNOSTIC REPORT")
    print("=" * 55)

    for reason, count in diagnostic.items():

        print(
            f"{reason}: {count}"
        )

    for category, title in [
        ("competition", "COMPETITION MATCHING EXAMPLES"),
        ("team", "TEAM MATCHING EXAMPLES"),
        ("insufficient", "INSUFFICIENT MATCH HISTORY EXAMPLES"),
        ("other", "OTHER ERRORS")
    ]:

        print("")
        print(title)

        if examples[category]:

            for example in examples[category]:
                print(f"- {example}")

        else:
            print("None recorded.")

    print("=" * 55)

    # --------------------------------------------------------
    # RANK PICKS
    # --------------------------------------------------------

    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    picks = picks[:3]

    # --------------------------------------------------------
    # DASHBOARD DATA
    # --------------------------------------------------------

    payload = {

        "generated_at": now.isoformat(),

        "date": date,

        "timezone": TIMEZONE,

        "fixtures_found": len(fixtures),

        "fixtures_analyzed": fixtures_analyzed,

        "teams_form_checked": len(teams_checked),

        "teams_checked": len(teams_checked),

        "fixtures_skipped": fixtures_skipped,

        "picks": picks,

        "diagnostics": diagnostic,

        "diagnostic_examples": examples,

        "notice": (
            "Probabilities are statistical model estimates, "
            "not guarantees. The model uses the last five "
            "completed matches available in the dataset. "
            "Odds are not supplied by this version."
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
    print("=" * 55)
    print("BONAFIDE AI ANALYSIS COMPLETE")
    print("=" * 55)

    print(f"Fixtures found: {len(fixtures)}")
    print(f"Fixtures analyzed: {fixtures_analyzed}")
    print(f"Teams checked: {len(teams_checked)}")
    print(f"Fixtures skipped: {fixtures_skipped}")
    print(f"Strong picks published: {len(picks)}")

    print(f"Dashboard data saved to: {OUTPUT_FILE}")

    print("=" * 55)


if __name__ == "__main__":
    main()
