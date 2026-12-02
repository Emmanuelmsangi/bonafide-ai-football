
import csv
import io
import json
import math
import os
import re
import unicodedata
import zipfile
from datetime import datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

import requests

# ==================================================
# BONAFIDE AI CONFIGURATION
# ==================================================

API = "https://v3.football.api-sports.io"
API_KEY = os.getenv("APISPORTS_KEY", "").strip()

TIMEZONE = os.getenv("TIMEZONE", "America/Chicago")

OUTPUT_FILE = "docs/data.json"

DATA_ZIP_URL = (
    "https://github.com/oladeeayo/open-matchday/"
    "archive/refs/heads/master.zip"
)

LEAGUE_INDEX_URL = (
    "https://raw.githubusercontent.com/oladeeayo/"
    "open-matchday/master/LEAGUE_INDEX.md"
)

SEASON_CODE = "2627"
MAX_FIXTURES = 20
MIN_CONFIDENCE = 0.62

session = requests.Session()
session.headers.update({
    "User-Agent": "BONAFIDE-AI-Football/1.0"
})


# ==================================================
# TEXT HELPERS
# ==================================================

def normalize_name(value):
    value = unicodedata.normalize("NFKD", str(value))
    value = "".join(
        char for char in value
        if not unicodedata.combining(char)
    )

    value = value.lower()

    value = re.sub(
        r"\b(fc|afc|sc|cf)\b",
        "",
        value
    )

    value = re.sub(r"[^a-z0-9]", "", value)

    return value


def download_file(url, timeout=180):
    response = session.get(
        url,
        timeout=timeout
    )

    response.raise_for_status()

    return response


# ==================================================
# API-FOOTBALL FIXTURES
# ==================================================

def get_fixtures(date):
    if not API_KEY:
        raise RuntimeError(
            "APISPORTS_KEY is missing. "
            "Check GitHub Actions secrets."
        )

    print("Downloading today's fixtures...")

    response = session.get(
        f"{API}/fixtures",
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

    return data.get("response", [])


# ==================================================
# COMPETITION INDEX
# ==================================================

def load_league_index():
    print("Downloading competition index...")

    response = download_file(
        LEAGUE_INDEX_URL,
        timeout=45
    )

    competitions = {}

    for line in response.text.splitlines():

        # IMPORTANT:
        # The source index rows do not necessarily
        # begin with a pipe character.
        if "|" not in line:
            continue

        cells = [
            item.strip()
            for item in line.split("|")
        ]

        if len(cells) < 3:
            continue

        folder = cells[0].strip().strip("`").strip()
        league = cells[1].strip()
        country = cells[2].strip()

        if (
            not folder
            or not league
            or folder.lower() == "folder"
            or folder.startswith("---")
        ):
            continue

        competitions[folder] = {
            "league": league,
            "country": country
        }

    print(
        f"Competition index loaded: "
        f"{len(competitions)} competitions."
    )

    if not competitions:
        raise RuntimeError(
            "No competitions were found in LEAGUE_INDEX.md. "
            "Check the downloaded index format."
        )

    return competitions


# ==================================================
# DOWNLOAD CURRENT-SEASON RESULTS
# ==================================================

def load_results(index):
    print("Downloading current-season results...")

    response = download_file(
        DATA_ZIP_URL,
        timeout=240
    )

    print(
        "Dataset download completed: "
        f"{len(response.content) / 1024 / 1024:.1f} MB"
    )

    archive = zipfile.ZipFile(
        io.BytesIO(response.content)
    )

    results = {}

    csv_files = [
        filename
        for filename in archive.namelist()
        if filename.endswith(
            f"results_{SEASON_CODE}.csv"
        )
        and "/data/" in filename
    ]

    print(
        f"Results CSV files discovered: {len(csv_files)}"
    )

    for filename in csv_files:

        parts = filename.split("/")

        if len(parts) < 3:
            continue

        folder = parts[-2]

        if folder not in index:
            print(
                f"Competition folder not in index: {folder}"
            )
            continue

        matches = []

        with archive.open(filename) as raw:

            text = io.TextIOWrapper(
                raw,
                encoding="utf-8-sig",
                newline=""
            )

            reader = csv.DictReader(text)

            for row in reader:
                try:
                    match_date = row.get("date", "").strip()

                    home = row.get("home", "").strip()
                    away = row.get("away", "").strip()

                    home_goals = row.get("ft_home", "").strip()
                    away_goals = row.get("ft_away", "").strip()

                    if not all([
                        match_date,
                        home,
                        away,
                        home_goals,
                        away_goals
                    ]):
                        continue

                    datetime.strptime(
                        match_date,
                        "%Y-%m-%d"
                    )

                    matches.append({
                        "date": match_date,
                        "home": home,
                        "away": away,
                        "home_goals": int(home_goals),
                        "away_goals": int(away_goals)
                    })

                except (
                    ValueError,
                    TypeError,
                    KeyError
                ):
                    continue

        if matches:
            results[folder] = {
                "league": index[folder]["league"],
                "country": index[folder]["country"],
                "matches": matches
            }

            print(
                f"Loaded {len(matches)} results: "
                f"{index[folder]['league']}"
            )

    total_matches = sum(
        len(item["matches"])
        for item in results.values()
    )

    print(
        f"COMPETITIONS WITH RESULTS: {len(results)}"
    )

    print(
        f"TOTAL COMPLETED MATCHES: {total_matches}"
    )

    if not results:
        raise RuntimeError(
            "No current-season results were loaded. "
            "Check ZIP file structure and season code."
        )

    return results


# ==================================================
# MATCH COMPETITION
# ==================================================

def find_competition(fixture, dataset):

    league_info = fixture.get("league", {})

    wanted_league = normalize_name(
        league_info.get("name", "")
    )

    wanted_country = normalize_name(
        league_info.get("country", "")
    )

    candidates = []

    for folder, data in dataset.items():

        actual_league = normalize_name(
            data["league"]
        )

        actual_country = normalize_name(
            data["country"]
        )

        if actual_league == wanted_league:
            candidates.append({
                "folder": folder,
                "country": actual_country
            })

    if not candidates:
        return None

    exact_country = [
        item["folder"]
        for item in candidates
        if item["country"] == wanted_country
    ]

    if len(exact_country) == 1:
        return exact_country[0]

    if len(candidates) == 1:
        return candidates[0]["folder"]

    return None


# ==================================================
# MATCH TEAM NAMES
# ==================================================

def find_team(wanted_name, available_names):

    wanted = normalize_name(wanted_name)

    exact = [
        name
        for name in available_names
        if normalize_name(name) == wanted
    ]

    if len(exact) == 1:
        return exact[0]

    if len(exact) > 1:
        return None

    matches = []

    for name in available_names:

        candidate = normalize_name(name)

        score = SequenceMatcher(
            None,
            wanted,
            candidate
        ).ratio()

        if score >= 0.94:
            matches.append((score, name))

    matches.sort(
        key=lambda item: item[0],
        reverse=True
    )

    if not matches:
        return None

    if (
        len(matches) > 1
        and matches[0][0] - matches[1][0] < 0.03
    ):
        return None

    return matches[0][1]


# ==================================================
# LAST FIVE MATCHES
# ==================================================

def team_form(team_name, matches, today):

    names = set()

    for match in matches:
        names.add(match["home"])
        names.add(match["away"])

    matched_name = find_team(
        team_name,
        names
    )

    if not matched_name:
        return None

    team_key = normalize_name(matched_name)

    recent_matches = []

    for match in matches:

        if match["date"] > today:
            continue

        if (
            normalize_name(match["home"]) == team_key
            or normalize_name(match["away"]) == team_key
        ):
            recent_matches.append(match)

    recent_matches.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    recent_matches = recent_matches[:5]

    if len(recent_matches) < 5:
        return None

    goals_for = 0
    goals_against = 0

    for match in recent_matches:

        is_home = (
            normalize_name(match["home"]) == team_key
        )

        if is_home:
            goals_for += match["home_goals"]
            goals_against += match["away_goals"]

        else:
            goals_for += match["away_goals"]
            goals_against += match["home_goals"]

    return {
        "gf": goals_for / 5,
        "ga": goals_against / 5,
        "played": 5,
        "team_name": matched_name
    }


# ==================================================
# POISSON PROBABILITY MODEL
# ==================================================

def poisson(lam, goals):

    return (
        math.exp(-lam)
        * (lam ** goals)
        / math.factorial(goals)
    )


def calculate_probabilities(home_xg, away_xg):

    home_distribution = [
        poisson(home_xg, i)
        for i in range(9)
    ]

    away_distribution = [
        poisson(away_xg, i)
        for i in range(9)
    ]

    home_win = 0
    draw = 0
    away_win = 0

    over15 = 0
    over25 = 0
    over35 = 0
    btts = 0

    for home_goals in range(9):

        for away_goals in range(9):

            probability = (
                home_distribution[home_goals]
                * away_distribution[away_goals]
            )

            if home_goals > away_goals:
                home_win += probability

            elif home_goals == away_goals:
                draw += probability

            else:
                away_win += probability

            total_goals = home_goals + away_goals

            if total_goals >= 2:
                over15 += probability

            if total_goals >= 3:
                over25 += probability

            if total_goals >= 4:
                over35 += probability

            if home_goals > 0 and away_goals > 0:
                btts += probability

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
        "Both teams to score — Yes": btts,
        "Both teams to score — No": 1 - btts
    }


# ==================================================
# MAIN PROGRAM
# ==================================================

def main():

    now = datetime.now(
        ZoneInfo(TIMEZONE)
    )

    today = now.strftime("%Y-%m-%d")

    print("=" * 55)
    print("BONAFIDE AI FOOTBALL ANALYSIS")
    print(f"Date: {today}")
    print("=" * 55)

    # 1. Download fixtures.
    all_fixtures = get_fixtures(today)

    fixtures = [
        fixture
        for fixture in all_fixtures
        if fixture.get("fixture", {})
        .get("status", {})
        .get("short") in {"NS", "TBD"}
    ]

    print(
        f"Upcoming fixtures found: {len(fixtures)}"
    )

    # 2. Load competition index.
    index = load_league_index()

    # 3. Load results.
    dataset = load_results(index)

    # 4. Analyze fixtures.
    selected_fixtures = fixtures[:MAX_FIXTURES]

    picks = []

    fixtures_with_form = 0
    teams_form_checked = 0
    skipped = 0

    for fixture in selected_fixtures:

        home = fixture["teams"]["home"]
        away = fixture["teams"]["away"]

        home_name = home["name"]
        away_name = away["name"]

        league_name = fixture.get(
            "league", {}
        ).get("name", "Unknown competition")

        folder = find_competition(
            fixture,
            dataset
        )

        if not folder:

            print(
                f"NO COMPETITION MATCH: "
                f"{league_name}"
            )

            skipped += 1
            continue

        matches = dataset[folder]["matches"]

        home_form = team_form(
            home_name,
            matches,
            today
        )

        away_form = team_form(
            away_name,
            matches,
            today
        )

        if not home_form or not away_form:

            print(
                f"NO FIVE-MATCH FORM: "
                f"{home_name} vs {away_name}"
            )

            skipped += 1
            continue

        teams_form_checked += 2
        fixtures_with_form += 1

        print(
            f"FORM SUCCESS: {home_name} "
            f"vs {away_name}"
        )

        # Expected goals.
        home_xg = max(
            0.2,
            min(
                3.5,
                0.6 * home_form["gf"]
                + 0.4 * away_form["ga"]
            )
        )

        away_xg = max(
            0.2,
            min(
                3.5,
                0.6 * away_form["gf"]
                + 0.4 * home_form["ga"]
            )
        )

        probabilities = calculate_probabilities(
            home_xg,
            away_xg
        )

        market, probability = max(
            probabilities.items(),
            key=lambda item: item[1]
        )

        if probability < MIN_CONFIDENCE:
            continue

        picks.append({
            "fixture_id": fixture["fixture"]["id"],
            "home": home_name,
            "away": away_name,
            "league": league_name,
            "country": fixture.get(
                "league", {}
            ).get("country", ""),
            "kickoff": fixture["fixture"]["date"],
            "market": market,
            "probability": round(
                probability * 100,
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
                "Both teams' last five completed "
                "2026/27 matches"
            ),
            "reason": (
                f"Expected goals: {home_xg:.2f} "
                f"for {home_name} and {away_xg:.2f} "
                f"for {away_name}. Based on recent "
                "scoring and conceding rates."
            )
        })

    # 5. Rank predictions.
    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    picks = picks[:3]

    # 6. Build dashboard data.
    payload = {
        "generated_at": now.isoformat(),
        "date": today,
        "timezone": TIMEZONE,

        "fixtures_found": len(fixtures),
        "fixtures_analyzed": len(selected_fixtures),

        # Include both names for dashboard compatibility.
        "teams_checked": teams_form_checked,
        "teams_form_checked": teams_form_checked,

        "fixtures_with_form": fixtures_with_form,
        "fixtures_skipped": skipped,

        "picks": picks,

        "notice": (
            "Probabilities are statistical model estimates, "
            "not guarantees. Recent results are supplied by "
            "open-matchday, updated daily, not live. "
            "Competition coverage varies. Bookmaker odds "
            "are not currently supplied. Source: "
            "https://github.com/oladeeayo/open-matchday. "
            "For informational, non-commercial use."
        )
    }

    # 7. Save data.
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

    # 8. Final report.
    print("=" * 55)
    print("BONAFIDE AI ANALYSIS FINISHED")
    print(f"Upcoming fixtures: {len(fixtures)}")
    print(f"Fixtures examined: {len(selected_fixtures)}")
    print(f"Competitions loaded: {len(dataset)}")
    print(f"Teams with form: {teams_form_checked}")
    print(f"Fixtures with form: {fixtures_with_form}")
    print(f"Fixtures skipped: {skipped}")
    print(f"Top picks published: {len(picks)}")
    print("=" * 55)


if __name__ == "__main__":
    main()
