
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
        headers={
            "x-apisports-key": API_KEY
        },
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

    value = unicodedata.normalize(
        "NFKD",
        value
    )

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

        # Supports Markdown tables with or without
        # leading and trailing pipe characters.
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

    # Remove duplicate folder entries.
    unique = {}

    for competition in competitions:
        unique[competition["folder"]] = competition

    competitions = list(unique.values())

    print(
        f"Competition index loaded: "
        f"{len(competitions)} competitions."
    )

    if not competitions:
        print("Index preview:")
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
            "No completed match results were loaded "
            "from the football dataset."
        )

    return results_by_folder


# ============================================================
# MATCH API COMPETITION TO DATASET COMPETITION
# ============================================================

def find_competition(api_league, competitions):

    league_name = normalize(
        api_league.get("name", "")
    )

    country_name = normalize(
        api_league.get("country", "")
    )

    exact_matches = []

    for competition in competitions:

        if normalize(competition["league"]) != league_name:
            continue

        dataset_country = normalize(
            competition["country"]
        )

        if dataset_country == country_name:
            exact_matches.append(competition)

    if len(exact_matches) == 1:
        return exact_matches[0]

    if len(exact_matches) > 1:
        return None

    # Some international competitions use
    # different country labels between providers.
    name_matches = [
        competition
        for competition in competitions
        if normalize(competition["league"]) == league_name
    ]

    if len(name_matches) == 1:
        return name_matches[0]

    return None


# ============================================================
# MATCH TEAM NAMES
# ============================================================

def find_team_name(team_name, rows):

    target = normalize(team_name)

    available = set()

    for row in rows:
        available.add(row["home"])
        available.add(row["away"])

    # First try exact normalized matching.
    exact = [
        name
        for name in available
        if normalize(name) == target
    ]

    if len(exact) == 1:
        return exact[0]

    if len(exact) > 1:
        return None

    # Then try a conservative fuzzy match.
    scores = []

    for name in available:

        score = difflib.SequenceMatcher(
            None,
            target,
            normalize(name)
        ).ratio()

        scores.append((score, name))

    scores.sort(
        key=lambda item: item[0],
        reverse=True
    )

    if not scores:
        return None

    best_score, best_name = scores[0]

    if best_score < 0.90:
        return None

    # Reject ambiguous close matches.
    if (
        len(scores) > 1
        and best_score - scores[1][0] < 0.025
    ):
        return None

    return best_name


# ============================================================
# LAST FIVE COMPLETED MATCHES
# ============================================================

def team_form(team_name, rows, cutoff_date):

    matched_name = find_team_name(
        team_name,
        rows
    )

    if not matched_name:
        return None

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

    # Require all five matches.
    if len(matches) < 5:
        return None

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
        "matches": matches
    }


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

            total_goals = (
                home_goals + away_goals
            )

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

    # 1. Get today's fixtures.
    print("Downloading today's fixtures...")

    fixtures = get_today_fixtures(date)

    print(
        f"Upcoming fixtures found: {len(fixtures)}"
    )

    # 2. Load the competition index.
    competitions = load_league_index()

    # 3. Load all available results.
    results_by_folder = load_results(
        competitions
    )

    # 4. Analyze today's fixtures.
    picks = []

    fixtures_analyzed = 0
    fixtures_skipped = 0

    teams_checked = set()

    # Cache form calculations to avoid repeated work.
    form_cache = {}

    fixtures_to_analyze = fixtures[:MAX_FIXTURES]

    print("")
    print("Starting fixture analysis...")

    for fixture in fixtures_to_analyze:

        try:

            league = fixture.get("league", {})

            competition = find_competition(
                league,
                competitions
            )

            if not competition:

                fixtures_skipped += 1
                continue

            folder = competition["folder"]

            rows = results_by_folder.get(folder)

            if not rows:

                fixtures_skipped += 1
                continue

            home = fixture["teams"]["home"]
            away = fixture["teams"]["away"]

            kickoff = fixture["fixture"]["date"]

            fixture_date = kickoff[:10]

            home_name = home["name"]
            away_name = away["name"]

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

                form_cache[home_key] = team_form(
                    home_name,
                    rows,
                    fixture_date
                )

            if away_key not in form_cache:

                form_cache[away_key] = team_form(
                    away_name,
                    rows,
                    fixture_date
                )

            home_form = form_cache[home_key]
            away_form = form_cache[away_key]

            if not home_form or not away_form:

                fixtures_skipped += 1
                continue

            teams_checked.add(home_key)
            teams_checked.add(away_key)

            # Expected goals calculation.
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

            # Select the strongest market.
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

            print(
                "Fixture skipped due to an error: "
                f"{error}"
            )

    # 5. Rank the picks.
    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    # Publish only the top three.
    picks = picks[:3]

    # 6. Prepare dashboard data.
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

        "notice": (
            "Probabilities are statistical model estimates, "
            "not guarantees. The model uses the last five "
            "completed matches available in the dataset. "
            "Odds are not supplied by this version."
        )
    }

    # 7. Save dashboard data.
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

    # 8. Print final diagnostics.
    print("")
    print("=" * 55)
    print("BONAFIDE AI ANALYSIS COMPLETE")
    print("=" * 55)

    print(
        f"Fixtures found: {len(fixtures)}"
    )

    print(
        f"Fixtures analyzed: {fixtures_analyzed}"
    )

    print(
        f"Teams checked: {len(teams_checked)}"
    )

    print(
        f"Fixtures skipped: {fixtures_skipped}"
    )

    print(
        f"Strong picks published: {len(picks)}"
    )

    print(
        f"Dashboard data saved to: {OUTPUT_FILE}"
    )

    print("=" * 55)


if __name__ == "__main__":
    main()
