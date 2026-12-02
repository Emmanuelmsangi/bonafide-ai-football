
import csv
import io
import json
import math
import os
import re
import time
import zipfile
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

import requests

# --------------------------------------------------
# BONAFIDE AI SETTINGS
# --------------------------------------------------

API = "https://v3.football.api-sports.io"
KEY = os.getenv("APISPORTS_KEY", "").strip()
TZ = os.getenv("TIMEZONE", "America/Chicago")
OUT = os.path.join("docs", "data.json")

DATA_REPO = "https://github.com/oladeeayo/open-matchday"
DATA_ZIP = (
    "https://github.com/oladeeayo/open-matchday/"
    "archive/refs/heads/master.zip"
)
DATA_INDEX = (
    "https://raw.githubusercontent.com/oladeeayo/"
    "open-matchday/master/LEAGUE_INDEX.md"
)

SEASON_CODE = "2627"
MAX_FIXTURES = 20

session = requests.Session()
session.headers.update({
    "User-Agent": "BONAFIDE-AI-Football-Predictor/1.0"
})


# --------------------------------------------------
# GENERAL HELPERS
# --------------------------------------------------

def normalize_name(value):
    value = unicodedata.normalize("NFKD", str(value))
    value = "".join(
        c for c in value if not unicodedata.combining(c)
    )
    value = value.lower()
    value = re.sub(r"\b(fc|afc|sc|cf)\b", "", value)
    value = re.sub(r"[^a-z0-9]", "", value)
    return value


def safe_get(url, timeout=120):
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return response


def api_get(endpoint, params):
    if not KEY:
        raise RuntimeError(
            "APISPORTS_KEY is missing from GitHub Actions secrets."
        )

    response = session.get(
        f"{API}/{endpoint}",
        headers={"x-apisports-key": KEY},
        params=params,
        timeout=40
    )

    response.raise_for_status()
    data = response.json()

    if data.get("errors"):
        raise RuntimeError(f"API error: {data['errors']}")

    return data.get("response", [])


# --------------------------------------------------
# DOWNLOAD OPEN-MATCHDAY DATA
# --------------------------------------------------

def load_league_index():
    print("Downloading open-matchday competition index...")

    response = safe_get(DATA_INDEX, timeout=40)

    leagues = {}

    for line in response.text.splitlines():
        if not line.startswith("|"):
            continue

        cells = [
            item.strip()
            for item in line.strip().strip("|").split("|")
        ]

        if len(cells) < 3:
            continue

        folder = cells[0].strip("`")
        league_name = cells[1]
        country = cells[2]

        if (
            folder
            and league_name
            and folder.lower() != "folder"
            and not folder.startswith("---")
        ):
            leagues[folder] = {
                "name": league_name,
                "country": country
            }

    return leagues


def load_match_results():
    print("Downloading current-season football results...")

    response = safe_get(DATA_ZIP, timeout=180)

    print(
        f"Dataset downloaded: "
        f"{len(response.content) / 1024 / 1024:.1f} MB"
    )

    index = load_league_index()
    results = {}

    archive = zipfile.ZipFile(
        io.BytesIO(response.content)
    )

    files = [
        name for name in archive.namelist()
        if name.endswith(f"results_{SEASON_CODE}.csv")
        and "/data/" in name
    ]

    for filename in files:
        parts = filename.split("/")

        if len(parts) < 3:
            continue

        folder = parts[-2]
        league_info = index.get(folder)

        if not league_info:
            continue

        with archive.open(filename) as raw:
            text = io.TextIOWrapper(
                raw,
                encoding="utf-8-sig",
                newline=""
            )

            reader = csv.DictReader(text)
            rows = []

            for row in reader:
                try:
                    match_date = row.get("date", "")
                    home_goals = int(row["ft_home"])
                    away_goals = int(row["ft_away"])

                    if not match_date:
                        continue

                    rows.append({
                        "date": match_date,
                        "home": row["home"],
                        "away": row["away"],
                        "home_goals": home_goals,
                        "away_goals": away_goals
                    })

                except (ValueError, TypeError, KeyError):
                    continue

        if rows:
            results[folder] = {
                "league": league_info["name"],
                "country": league_info["country"],
                "matches": rows
            }

    print(
        f"Loaded results from {len(results)} competitions."
    )

    return results


# --------------------------------------------------
# MATCH FIXTURE COMPETITION TO DATASET
# --------------------------------------------------

def find_competition(fixture, dataset):
    league = fixture.get("league", {})
    wanted_league = normalize_name(league.get("name", ""))
    wanted_country = normalize_name(league.get("country", ""))

    candidates = []

    for folder, data in dataset.items():
        if normalize_name(data["league"]) != wanted_league:
            continue

        country = normalize_name(data["country"])

        candidates.append((folder, country))

    if not candidates:
        return None

    # Prefer an exact country match.
    country_matches = [
        folder for folder, country in candidates
        if country == wanted_country
    ]

    if len(country_matches) == 1:
        return country_matches[0]

    # If the league name is unique, use it.
    if len(candidates) == 1:
        return candidates[0][0]

    # Ambiguous competitions are skipped.
    return None


# --------------------------------------------------
# MATCH TEAM NAMES SAFELY
# --------------------------------------------------

def match_team_name(wanted, available_names):
    wanted_key = normalize_name(wanted)

    exact = [
        name for name in available_names
        if normalize_name(name) == wanted_key
    ]

    if len(exact) == 1:
        return exact[0]

    if len(exact) > 1:
        return None

    # Allow only very close spelling matches.
    scored = []

    for name in available_names:
        score = SequenceMatcher(
            None,
            wanted_key,
            normalize_name(name)
        ).ratio()

        if score >= 0.94:
            scored.append((score, name))

    scored.sort(reverse=True)

    if not scored:
        return None

    if (
        len(scored) > 1
        and scored[0][0] - scored[1][0] < 0.03
    ):
        return None

    return scored[0][1]


# --------------------------------------------------
# CALCULATE LAST FIVE MATCHES
# --------------------------------------------------

def team_form(team_name, matches, today):
    all_names = set()

    for match in matches:
        all_names.add(match["home"])
        all_names.add(match["away"])

    matched_name = match_team_name(
        team_name,
        all_names
    )

    if not matched_name:
        return None

    form_matches = []

    for match in matches:
        if match["date"] > today:
            continue

        if (
            normalize_name(match["home"])
            == normalize_name(matched_name)
            or normalize_name(match["away"])
            == normalize_name(matched_name)
        ):
            form_matches.append(match)

    form_matches.sort(
        key=lambda item: item["date"],
        reverse=True
    )

    recent = form_matches[:5]

    # Require five actual completed matches.
    if len(recent) < 5:
        return None

    goals_for = 0
    goals_against = 0

    for match in recent:
        is_home = (
            normalize_name(match["home"])
            == normalize_name(matched_name)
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


# --------------------------------------------------
# GOAL PROBABILITY MODEL
# --------------------------------------------------

def poisson(lam, k):
    return (
        math.exp(-lam)
        * (lam ** k)
        / math.factorial(k)
    )


def goal_probs(home_xg, away_xg):
    home_probabilities = [
        poisson(home_xg, i) for i in range(9)
    ]

    away_probabilities = [
        poisson(away_xg, i) for i in range(9)
    ]

    home = draw = away = 0.0
    over15 = over25 = over35 = btts = 0.0

    for h in range(9):
        for a in range(9):
            probability = (
                home_probabilities[h]
                * away_probabilities[a]
            )

            if h > a:
                home += probability
            elif h == a:
                draw += probability
            else:
                away += probability

            if h + a >= 2:
                over15 += probability

            if h + a >= 3:
                over25 += probability

            if h + a >= 4:
                over35 += probability

            if h > 0 and a > 0:
                btts += probability

    return {
        "Home win": home,
        "Draw": draw,
        "Away win": away,
        "Home or Draw (1X)": home + draw,
        "Away or Draw (X2)": away + draw,
        "Over 1.5 goals": over15,
        "Under 3.5 goals": 1 - over35,
        "Over 2.5 goals": over25,
        "Under 2.5 goals": 1 - over25,
        "Both teams to score — Yes": btts,
        "Both teams to score — No": 1 - btts
    }


# --------------------------------------------------
# MAIN ANALYSIS
# --------------------------------------------------

def main():
    now = datetime.now(ZoneInfo(TZ))
    today = now.strftime("%Y-%m-%d")

    print("=" * 55)
    print("BONAFIDE AI FOOTBALL ANALYSIS")
    print(f"Analysis date: {today}")
    print("=" * 55)

    # Step 1: Get today's fixtures from API-Football.
    fixtures = api_get(
        "fixtures",
        {
            "date": today,
            "timezone": TZ
        }
    )

    fixtures = [
        fixture for fixture in fixtures
        if fixture.get("fixture", {})
        .get("status", {})
        .get("short") in {"NS", "TBD"}
    ]

    print(f"Upcoming fixtures found: {len(fixtures)}")

    # Step 2: Download the free current-season dataset.
    dataset = load_match_results()

    # Step 3: Analyze up to 20 fixtures.
    fixtures_to_analyze = fixtures[:MAX_FIXTURES]

    forms_checked = 0
    picks = []
    skipped = 0

    for fixture in fixtures_to_analyze:
        home = fixture["teams"]["home"]
        away = fixture["teams"]["away"]

        league_name = fixture.get(
            "league", {}
        ).get("name", "Competition")

        folder = find_competition(fixture, dataset)

        if not folder:
            print(
                f"Skipping {home['name']} vs {away['name']}: "
                f"competition not matched."
            )
            skipped += 1
            continue

        matches = dataset[folder]["matches"]

        home_form = team_form(
            home["name"], matches, today
        )

        away_form = team_form(
            away["name"], matches, today
        )

        if not home_form or not away_form:
            print(
                f"Skipping {home['name']} vs {away['name']}: "
                "five-match form unavailable."
            )
            skipped += 1
            continue

        forms_checked += 2

        print(
            f"Form retrieved: {home['name']} "
            f"and {away['name']}."
        )

        # Expected goals based on last five matches.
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

        probabilities = goal_probs(
            home_xg,
            away_xg
        )

        market, probability = max(
            probabilities.items(),
            key=lambda item: item[1]
        )

        # Do not force weak predictions.
        if probability < 0.62:
            continue

        kickoff = fixture["fixture"]["date"]

        picks.append({
            "fixture_id": fixture["fixture"]["id"],
            "home": home["name"],
            "away": away["name"],
            "league": league_name,
            "country": fixture.get(
                "league", {}
            ).get("country", ""),
            "kickoff": kickoff,
            "market": market,
            "probability": round(
                probability * 100, 1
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
                f"Estimated goals: {home_xg:.2f} "
                f"for {home['name']} and "
                f"{away_xg:.2f} for {away['name']}. "
                "Based on recent scoring and conceding rates."
            )
        })

    # Step 4: Rank and select the best three.
    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    picks = picks[:3]

    # Step 5: Publish dashboard data.
    payload = {
        "generated_at": now.isoformat(),
        "date": today,
        "timezone": TZ,
        "fixtures_found": len(fixtures),
        "fixtures_analyzed": len(fixtures_to_analyze),
        "teams_form_checked": forms_checked,
        "picks": picks,
        "notice": (
            "Probabilities are statistical model estimates, "
            "not guarantees. Recent results are supplied by "
            "open-matchday, updated daily, not live. "
            "Coverage varies by competition. "
            "Bookmaker odds are not currently supplied. "
            "Source: open-matchday "
            "(https://github.com/oladeeayo/open-matchday). "
            "For informational, non-commercial use."
        )
    }

    os.makedirs("docs", exist_ok=True)

    with open(OUT, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2)

    print("=" * 55)
    print(f"Fixtures found: {len(fixtures)}")
    print(f"Fixtures examined: {len(fixtures_to_analyze)}")
    print(f"Teams with five-match form: {forms_checked}")
    print(f"Fixtures skipped: {skipped}")
    print(f"Top picks published: {len(picks)}")
    print("=" * 55)


if __name__ == "__main__":
    main()
