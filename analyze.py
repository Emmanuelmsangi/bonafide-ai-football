
import json
import math
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

API = "https://v3.football.api-sports.io"
KEY = os.getenv("APISPORTS_KEY", "").strip()
TZ = os.getenv("TIMEZONE", "America/Chicago")
OUT = os.path.join("docs", "data.json")

# Keep API usage within a conservative free-plan request rate.
MAX_TEAM_REQUESTS = 20
MIN_REQUEST_INTERVAL = 6.5
MAX_RETRIES = 2

_last_request_time = 0.0
session = requests.Session()


def api_get(endpoint, params):
    global _last_request_time

    if not KEY:
        raise RuntimeError(
            "Missing APISPORTS_KEY. Add it under "
            "Settings -> Secrets and variables -> Actions."
        )

    url = f"{API}/{endpoint}"

    for attempt in range(MAX_RETRIES + 1):
        elapsed = time.monotonic() - _last_request_time
        if elapsed < MIN_REQUEST_INTERVAL:
            time.sleep(MIN_REQUEST_INTERVAL - elapsed)

        try:
            response = session.get(
                url,
                headers={"x-apisports-key": KEY},
                params=params,
                timeout=40
            )
            _last_request_time = time.monotonic()

            if response.status_code == 429:
                if attempt < MAX_RETRIES:
                    wait = 65 * (attempt + 1)
                    print(
                        f"API rate limit reached. "
                        f"Waiting {wait} seconds before retry."
                    )
                    time.sleep(wait)
                    continue

            response.raise_for_status()
            data = response.json()

            if data.get("errors"):
                raise RuntimeError(
                    f"API error: {data['errors']}"
                )

            return data.get("response", [])

        except requests.RequestException:
            if attempt < MAX_RETRIES:
                time.sleep(10 * (attempt + 1))
                continue
            raise

    return []


def poisson(lam, k):
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def goal_probs(home_xg, away_xg):
    hp = [poisson(home_xg, i) for i in range(9)]
    ap = [poisson(away_xg, i) for i in range(9)]

    home = draw = away = 0.0
    over15 = over25 = over35 = btts = 0.0

    for h in range(9):
        for a in range(9):
            p = hp[h] * ap[a]

            if h > a:
                home += p
            elif h == a:
                draw += p
            else:
                away += p

            if h + a >= 2:
                over15 += p

            if h + a >= 3:
                over25 += p

            if h + a >= 4:
                over35 += p

            if h > 0 and a > 0:
                btts += p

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
        "Both teams to score — No": 1 - btts,
    }


def finished(row):
    return (
        row.get("fixture", {})
        .get("status", {})
        .get("short") in {"FT", "AET", "PEN"}
    )


def team_form(team_id, end_date, season):
    """Retrieve a team's five most recent completed matches."""

    end = datetime.strptime(end_date, "%Y-%m-%d")
    start_date = (
        end - timedelta(days=120)
    ).strftime("%Y-%m-%d")

    rows = api_get(
        "fixtures",
        {
            "team": team_id,
            "season": season,
            "from": start_date,
            "to": end_date,
            "timezone": TZ
        }
    )

    rows = sorted(
        rows,
        key=lambda x: x.get("fixture", {}).get("date", ""),
        reverse=True
    )

    rows = [
        x for x in rows
        if finished(x)
        and x.get("goals", {}).get("home") is not None
        and x.get("goals", {}).get("away") is not None
    ]

    gf = 0
    ga = 0
    count = 0

    for match in rows[:5]:
        home_side = (
            match["teams"]["home"]["id"] == team_id
        )

        own = (
            match["goals"]["home"]
            if home_side
            else match["goals"]["away"]
        )

        against = (
            match["goals"]["away"]
            if home_side
            else match["goals"]["home"]
        )

        gf += own
        ga += against
        count += 1

    if count == 0:
        return None

    return {
        "gf": gf / count,
        "ga": ga / count,
        "played": count
    }


def fetch_odds(date):
    try:
        return api_get("odds", {"date": date, "page": 1})
    except Exception as error:
        print(f"Could not fetch odds: {error}")
        return []


def odds_for_fixture(odds_rows, fixture_id):
    found = {}

    for row in odds_rows:
        if row.get("fixture", {}).get("id") != fixture_id:
            continue

        for bookmaker in row.get("bookmakers", []):
            for bet in bookmaker.get("bets", []):
                name = (bet.get("name") or "").lower()

                for value in bet.get("values", []):
                    label = str(
                        value.get("value", "")
                    ).lower()

                    odd = value.get("odd")
                    if not odd:
                        continue

                    if "match winner" in name or name == "1x2":
                        key = {
                            "home": "Home win",
                            "draw": "Draw",
                            "away": "Away win"
                        }.get(label)

                    elif (
                        "over/under" in name
                        or "goals over/under" in name
                    ):
                        key = (
                            label.title() + " goals"
                            if label in {
                                "over 1.5",
                                "under 3.5",
                                "over 2.5",
                                "under 2.5"
                            }
                            else None
                        )

                    elif (
                        "both teams score" in name
                        or "both teams to score" in name
                    ):
                        key = (
                            "Both teams to score — " + label.title()
                            if label in {"yes", "no"}
                            else None
                        )
                    else:
                        key = None

                    if key:
                        try:
                            if (
                                key not in found
                                or float(odd) > float(found[key])
                            ):
                                found[key] = str(odd)
                        except (TypeError, ValueError):
                            found.setdefault(key, str(odd))

    return found


def main():
    now = datetime.now(ZoneInfo(TZ))
    date = now.strftime("%Y-%m-%d")

    print(
        f"Starting BONAFIDE AI Football Analysis: {date}"
    )

    # Get today's fixtures.
    fixtures = api_get(
        "fixtures",
        {
            "date": date,
            "timezone": TZ
        }
    )

    fixtures = [
        f for f in fixtures
        if f.get("fixture", {})
        .get("status", {})
        .get("short") in {"NS", "TBD"}
    ]

    print(f"Found {len(fixtures)} upcoming fixtures.")

    # Analyze a maximum of 20 fixtures.
    fixtures_to_analyze = fixtures[:20]

    # Retrieve bookmaker odds once.
    odds_rows = fetch_odds(date)

    # Collect team IDs and their competition seasons.
    team_seasons = {}

    for fixture in fixtures_to_analyze:
        season = fixture.get("league", {}).get("season")

        if not season:
            continue

        for side in ("home", "away"):
            team = fixture.get("teams", {}).get(side, {})
            team_id = team.get("id")

            if team_id:
                team_seasons.setdefault(team_id, season)

    team_ids = list(team_seasons.keys())[:MAX_TEAM_REQUESTS]

    # Retrieve each team's recent form.
    forms = {}

    for team_id in team_ids:
        season = team_seasons[team_id]

        try:
            form = team_form(team_id, date, season)
            forms[team_id] = form

            if form:
                print(
                    f"Team {team_id}: "
                    f"{form['played']} recent matches retrieved."
                )
            else:
                print(
                    f"No recent completed matches for team {team_id}."
                )

        except Exception as error:
            print(
                f"Could not fetch recent form for team "
                f"{team_id}: {error}"
            )

    picks = []

    # Analyze fixtures with recent form for both teams.
    for fixture in fixtures_to_analyze:
        home = fixture["teams"]["home"]
        away = fixture["teams"]["away"]

        home_form = forms.get(home["id"])
        away_form = forms.get(away["id"])

        if not home_form or not away_form:
            continue

        # Estimate expected goals.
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

        probabilities = goal_probs(home_xg, away_xg)

        market, probability = max(
            probabilities.items(),
            key=lambda item: item[1]
        )

        # Only publish selections with at least 62% probability.
        if probability < 0.62:
            continue

        fixture_id = fixture["fixture"]["id"]
        kickoff = fixture["fixture"]["date"]

        odds = odds_for_fixture(odds_rows, fixture_id)

        picks.append({
            "fixture_id": fixture_id,
            "home": home["name"],
            "away": away["name"],
            "league": fixture.get("league", {}).get(
                "name", "Competition"
            ),
            "country": fixture.get("league", {}).get(
                "country", ""
            ),
            "kickoff": kickoff,
            "market": market,
            "probability": round(probability * 100, 1),
            "odds": odds.get(market, "Not available"),
            "all_probabilities": {
                key: round(value * 100, 1)
                for key, value in probabilities.items()
            },
            "expected_goals": {
                "home": round(home_xg, 2),
                "away": round(away_xg, 2)
            },
            "data_quality": (
                "Both teams' last five finished matches"
            ),
            "reason": (
                f"Model estimate based on recent scoring "
                f"and conceding rates; expected goals "
                f"{home_xg:.2f}–{away_xg:.2f}."
            )
        })

    # Rank selections by estimated probability.
    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    # Publish no more than three selections.
    picks = picks[:3]

    payload = {
        "generated_at": now.isoformat(),
        "date": date,
        "timezone": TZ,
        "fixtures_found": len(fixtures),
        "fixtures_analyzed": len(fixtures_to_analyze),
        "teams_form_checked": len(forms),
        "picks": picks,
        "notice": (
            "Probabilities are model estimates, not guarantees. "
            "Odds may be unavailable. Free API coverage and "
            "request limits apply."
        )
    }

    # Save data for the website.
    os.makedirs("docs", exist_ok=True)

    with open(OUT, "w", encoding="utf-8") as file:
        json.dump(payload, file, indent=2)

    print(
        f"Teams checked: {len(forms)}"
    )

    print(
        f"Published {len(picks)} picks "
        f"from {len(fixtures)} fixtures."
    )


if __name__ == "__main__":
    main()
