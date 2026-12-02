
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

MAX_TEAM_REQUESTS = 40


def api_get(endpoint, params):
    if not KEY:
        raise RuntimeError(
            "Missing APISPORTS_KEY. Add it under "
            "Settings -> Secrets and variables -> Actions."
        )

    r = requests.get(
        f"{API}/{endpoint}",
        headers={"x-apisports-key": KEY},
        params=params,
        timeout=30
    )

    r.raise_for_status()
    data = r.json()

    if data.get("errors"):
        raise RuntimeError(f"API error: {data['errors']}")

    time.sleep(0.16)

    return data.get("response", [])


def poisson(lam, k):
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def goal_probs(home_xg, away_xg):
    hp = [poisson(home_xg, i) for i in range(9)]
    ap = [poisson(away_xg, i) for i in range(9)]

    home, draw, away = 0.0, 0.0, 0.0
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


def team_form(team_id, end_date):
    # Use a date range instead of the restricted "last" parameter.
    # This works around the API-Football free-plan limitation.

    end = datetime.strptime(end_date, "%Y-%m-%d")
    start_date = (end - timedelta(days=120)).strftime("%Y-%m-%d")

    rows = api_get(
        "fixtures",
        {
            "team": team_id,
            "from": start_date,
            "to": end_date,
            "timezone": TZ
        }
    )

    # Newest completed matches first.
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

    gf, ga, count = 0, 0, 0

    for x in rows[:5]:
        home_side = x["teams"]["home"]["id"] == team_id

        own = (
            x["goals"]["home"]
            if home_side
            else x["goals"]["away"]
        )

        against = (
            x["goals"]["away"]
            if home_side
            else x["goals"]["home"]
        )

        gf += own
        ga += against
        count += 1

    if not count:
        return None

    return {
        "gf": gf / count,
        "ga": ga / count,
        "played": count
    }


def fetch_odds(date):
    try:
        return api_get("odds", {"date": date, "page": 1})
    except Exception as e:
        print(f"Could not fetch odds: {e}")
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

    print(f"Starting BONAFIDE AI Football Analysis: {date}")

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

    # Retrieve available bookmaker odds.
    odds_rows = fetch_odds(date)

    # Analyze up to 20 upcoming fixtures.
    fixtures_to_analyze = fixtures[:20]

    # Collect unique team IDs.
    team_ids = []

    for f in fixtures_to_analyze:
        for side in ("home", "away"):
            tid = f.get("teams", {}).get(side, {}).get("id")

            if tid and tid not in team_ids:
                team_ids.append(tid)

    team_ids = team_ids[:MAX_TEAM_REQUESTS]

    # Retrieve each team's five most recent completed matches.
    forms = {}

    for tid in team_ids:
        try:
            forms[tid] = team_form(tid, date)

            if forms[tid]:
                print(
                    f"Team {tid}: "
                    f"{forms[tid]['played']} matches retrieved."
                )
            else:
                print(f"No recent completed matches for team {tid}.")

        except Exception as e:
            print(
                f"Could not fetch recent form for team {tid}: {e}"
            )

    picks = []

    # Analyze each fixture.
    for f in fixtures_to_analyze:
        home = f["teams"]["home"]
        away = f["teams"]["away"]

        hf = forms.get(home["id"])
        af = forms.get(away["id"])

        # Require recent form for both teams.
        if not hf or not af:
            continue

        # Expected goals calculation.
        hxg = max(
            0.2,
            min(3.5, 0.6 * hf["gf"] + 0.4 * af["ga"])
        )

        axg = max(
            0.2,
            min(3.5, 0.6 * af["gf"] + 0.4 * hf["ga"])
        )

        data_quality = "Both teams' last five finished matches"

        # Calculate probability for all supported markets.
        probs = goal_probs(hxg, axg)

        market, probability = max(
            probs.items(),
            key=lambda kv: kv[1]
        )

        # Avoid publishing predictions below 62%.
        if probability < 0.62:
            continue

        fixture_id = f["fixture"]["id"]
        kickoff = f["fixture"]["date"]

        odds = odds_for_fixture(
            odds_rows,
            fixture_id
        )

        picks.append({
            "fixture_id": fixture_id,
            "home": home["name"],
            "away": away["name"],
            "league": f.get("league", {}).get(
                "name", "Competition"
            ),
            "country": f.get("league", {}).get(
                "country", ""
            ),
            "kickoff": kickoff,
            "market": market,
            "probability": round(probability * 100, 1),
            "odds": odds.get(market, "Not available"),
            "all_probabilities": {
                k: round(v * 100, 1)
                for k, v in probs.items()
            },
            "expected_goals": {
                "home": round(hxg, 2),
                "away": round(axg, 2)
            },
            "data_quality": data_quality,
            "reason": (
                f"Model estimate based on recent "
                f"scoring/conceding rates; expected goals "
                f"{hxg:.2f}–{axg:.2f}."
            ),
        })

    # Rank predictions by probability.
    picks.sort(
        key=lambda x: x["probability"],
        reverse=True
    )

    # Publish the top three predictions.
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

    # Save dashboard data.
    os.makedirs("docs", exist_ok=True)

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, indent=2)

    print(
        f"Published {len(picks)} picks "
        f"from {len(fixtures)} fixtures."
    )


if __name__ == "__main__":
    main()
