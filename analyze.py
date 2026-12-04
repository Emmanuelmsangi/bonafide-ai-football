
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
REQUIRED_FORM_MATCHES = 5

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
# API-FOOTBALL FIXTURES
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

    return [
        fixture
        for fixture in data.get("response", [])
        if fixture.get("fixture", {})
        .get("status", {})
        .get("short") in {"NS", "TBD"}
    ]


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
# LAST FIVE MATCHES FROM ALL AVAILABLE COMPETITIONS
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

    over_under = {
        line: {"over": 0.0, "under": 0.0}
        for line in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5)
    }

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

            for line in over_under:
                if total_goals > line:
                    over_under[line]["over"] += probability
                else:
                    over_under[line]["under"] += probability

            if home_goals > 0 and away_goals > 0:
                btts_yes += probability

    probabilities = {
        "Home win": home_win,
        "Draw": draw,
        "Away win": away_win,
        "Home or Draw (1X)": home_win + draw,
        "Away or Draw (X2)": away_win + draw,
        "Both teams to score — Yes": btts_yes,
        "Both teams to score — No": 1 - btts_yes
    }

    for line, values in over_under.items():
        label = str(line)
        probabilities[f"Over {label} goals"] = values["over"]
        probabilities[f"Under {label} goals"] = values["under"]

    return probabilities


# ============================================================
# PREMIER BET TANZANIA MARKET AVAILABILITY CHECK
# ============================================================

PREMIER_BET_NAME = "Premier Bet"
PREMIER_BET_URL = "https://www.premierbet.co.tz/"
MAX_PREMIER_BET_FIXTURES_TO_CHECK = 20


def discover_premier_bet_bookmaker():
    """Look for Premier Bet in API-Football's bookmaker catalogue."""
    if not API_KEY:
        return None, "API key unavailable"

    try:
        response = requests.get(
            f"{API_URL}/odds/bookmakers",
            headers={"x-apisports-key": API_KEY},
            params={"search": "Premier"},
            timeout=25
        )
        response.raise_for_status()
        body = response.json()

        if body.get("errors"):
            return None, str(body["errors"])

        matches = []
        generic_matches = []

        for bookmaker in body.get("response", []):
            name = str(bookmaker.get("name", "")).strip()
            compact = normalize(name).replace(" ", "")
            country = normalize(bookmaker.get("country", ""))
            explicit_tanzania = (
                "tanzania" in compact
                or compact.endswith("premierbettz")
                or country in {"tanzania", "tz"}
            )

            if compact == "premierbet":
                generic_matches.append(bookmaker)

            if (
                compact in {"premierbettanzania", "premierbettz"}
                or explicit_tanzania
                and compact.startswith("premierbet")
            ):
                matches.append(bookmaker)

        if len(matches) == 1:
            return matches[0], "Tanzania-specific bookmaker listing found"

        if len(matches) > 1:
            return None, "Multiple Tanzania-specific Premier Bet matches"

        if generic_matches:
            return None, (
                "API-Football lists a generic Premier Bet bookmaker, "
                "but does not identify it as the Tanzania version. "
                "It will not be treated as verified PremierBet Tanzania."
            )

        names = [
            str(item.get("name", ""))
            for item in body.get("response", [])
        ]
        return None, (
            "PremierBet Tanzania not found in API-Football bookmaker catalogue. "
            f"Search returned: {', '.join(names[:8]) or 'no matches'}"
        )

    except Exception as error:
        return None, f"Bookmaker lookup failed: {error}"


def normalize_odds_market(bet_name, value):
    """Translate a bookmaker odds selection into a predictor market label."""
    name = normalize(bet_name)
    raw_value = str(value.get("value", "")).strip()
    value_key = normalize(raw_value)

    # Full-time goal totals only. Avoid corners, cards and half-time markets.
    if (
        "half" not in name
        and "corner" not in name
        and "card" not in name
        and (
            "goal" in name
            or name in {"over under", "total goals"}
        )
    ):
        match = re.search(
            r"^(over|under)\s*([0-9]+(?:[.,][0-9]+)?)$",
            raw_value,
            flags=re.IGNORECASE
        )

        if not match and value_key in {"over", "under"}:
            handicap = str(value.get("handicap", "")).replace(",", ".")
            if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", handicap):
                match = re.match(
                    r"^(over|under)$",
                    raw_value,
                    flags=re.IGNORECASE
                )
                if match:
                    direction = match.group(1).title()
                    line = float(handicap)
                    return f"{direction} {line:g} goals"

        if match:
            direction = match.group(1).title()
            line = float(match.group(2).replace(",", "."))
            if line in {0.5, 1.5, 2.5, 3.5, 4.5, 5.5}:
                return f"{direction} {line:g} goals"

    # Full-time match winner, double chance and BTTS.
    if "match winner" in name or name in {"winner", "match result"}:
        mapping = {
            "home": "Home win",
            "1": "Home win",
            "draw": "Draw",
            "x": "Draw",
            "away": "Away win",
            "2": "Away win"
        }
        if value_key in mapping:
            return mapping[value_key]

    if "double chance" in name:
        compact = value_key.replace(" ", "").replace("-", "/")
        mapping = {
            "homedraw": "Home or Draw (1X)",
            "1x": "Home or Draw (1X)",
            "drawaway": "Away or Draw (X2)",
            "x2": "Away or Draw (X2)"
        }
        if compact in mapping:
            return mapping[compact]

    if "both teams" in name and ("score" in name or "to score" in name):
        if value_key == "yes":
            return "Both teams to score — Yes"
        if value_key == "no":
            return "Both teams to score — No"

    return None


def get_premier_bet_fixture_markets(fixture_id, bookmaker_id):
    """Fetch actual Premier Bet options/decimal odds for one fixture."""
    if not API_KEY:
        return {}

    try:
        response = requests.get(
            f"{API_URL}/odds",
            headers={"x-apisports-key": API_KEY},
            params={
                "fixture": fixture_id,
                "bookmaker": bookmaker_id
            },
            timeout=30
        )
        response.raise_for_status()
        body = response.json()

        if body.get("errors"):
            print(
                f"Premier Bet odds warning for fixture {fixture_id}: "
                f"{body['errors']}"
            )
            return {}

        available = {}

        for fixture_odds in body.get("response", []):
            for bookmaker in fixture_odds.get("bookmakers", []):
                for bet in bookmaker.get("bets", []):
                    for value in bet.get("values", []):
                        market = normalize_odds_market(
                            bet.get("name", ""),
                            value
                        )

                        if not market:
                            continue

                        try:
                            decimal_odds = float(
                                str(value.get("odd", "")).replace(",", ".")
                            )
                        except (TypeError, ValueError):
                            continue

                        if decimal_odds <= 1.0:
                            continue

                        available[market] = {
                            "odds": round(decimal_odds, 3),
                            "bookmaker_market": bet.get("name", "")
                        }

        return available

    except Exception as error:
        print(
            f"Premier Bet odds lookup warning for fixture {fixture_id}: "
            f"{error}"
        )
        return {}


def verify_picks_with_premier_bet(picks):
    """
    Prefer market options actually returned for Premier Bet.
    If the bookmaker/feed is absent, keep model picks clearly labelled
    as unverified rather than pretending the bookmaker offers them.
    """
    bookmaker, lookup_status = discover_premier_bet_bookmaker()

    if not bookmaker:
        for pick in picks:
            pick["bookmaker"] = PREMIER_BET_NAME
            pick["bookmaker_url"] = PREMIER_BET_URL
            pick["market_availability"] = "NOT_VERIFIED"
            pick["odds"] = "Not verified"

        return picks, {
            "bookmaker": PREMIER_BET_NAME,
            "website": PREMIER_BET_URL,
            "provider": "API-Football",
            "status": "NOT_VERIFIED",
            "message": lookup_status,
            "fixtures_checked": 0,
            "fixtures_with_markets": 0
        }

    candidates = sorted(
        picks,
        key=lambda item: item.get("probability", 0),
        reverse=True
    )

    verified = []
    checked = 0

    for pick in candidates[:MAX_PREMIER_BET_FIXTURES_TO_CHECK]:
        checked += 1

        available = get_premier_bet_fixture_markets(
            pick.get("fixture_id"),
            bookmaker.get("id")
        )

        supported = []
        for market, details in available.items():
            probability = pick.get("all_probabilities", {}).get(market)
            if probability is None:
                continue

            probability = float(probability)
            if probability < MIN_PROBABILITY:
                continue

            supported.append((market, probability, details))

        if not supported:
            continue

        market, probability, details = max(
            supported,
            key=lambda item: item[1]
        )

        pick["market"] = market
        pick["probability"] = round(probability, 1)
        pick["odds"] = details["odds"]
        pick["bookmaker"] = bookmaker.get("name", PREMIER_BET_NAME)
        pick["bookmaker_url"] = PREMIER_BET_URL
        pick["market_availability"] = "VERIFIED"
        pick["bookmaker_market"] = details["bookmaker_market"]
        pick["reason"] = (
            pick.get("reason", "")
            + f" Premier Bet market verified; displayed bookmaker odds "
            f"{details['odds']}."
        )

        verified.append(pick)

    verified.sort(
        key=lambda item: item.get("probability", 0),
        reverse=True
    )

    return verified, {
        "bookmaker": bookmaker.get("name", PREMIER_BET_NAME),
        "bookmaker_id": bookmaker.get("id"),
        "website": PREMIER_BET_URL,
        "provider": "API-Football",
        "status": "VERIFIED" if verified else "NO_MATCHING_MARKETS",
        "message": (
            "Markets are selected only when API-Football returns a "
            "Premier Bet price for the fixture."
        ),
        "fixtures_checked": checked,
        "fixtures_with_markets": len(verified)
    }



# ============================================================
# PERFORMANCE TRACKER
# ============================================================

PERFORMANCE_FILE = "docs/performance.json"
MAX_RESULT_LOOKUPS_PER_RUN = 20
FINAL_FIXTURE_STATUSES = {"FT"}


def get_fixture_result(fixture_id):
    """Fetch a fixture's latest status and score from API-Football."""
    if not API_KEY:
        return None

    try:
        response = requests.get(
            f"{API_URL}/fixtures",
            headers={"x-apisports-key": API_KEY},
            params={"id": fixture_id},
            timeout=30
        )
        response.raise_for_status()
        body = response.json()

        if body.get("errors"):
            print(
                f"Result lookup warning for fixture {fixture_id}: "
                f"{body['errors']}"
            )
            return None

        results = body.get("response", [])
        if not results:
            return None

        item = results[0]
        status = (
            item.get("fixture", {})
            .get("status", {})
            .get("short", "")
        )
        goals = item.get("goals", {})

        return {
            "status": status,
            "home_goals": goals.get("home"),
            "away_goals": goals.get("away")
        }

    except Exception as error:
        print(
            f"Result lookup warning for fixture {fixture_id}: {error}"
        )
        return None


def evaluate_market(market, home_goals, away_goals):
    """Settle one of the markets produced by calculate_probabilities."""
    total = home_goals + away_goals

    outcomes = {
        "Home win": home_goals > away_goals,
        "Draw": home_goals == away_goals,
        "Away win": away_goals > home_goals,
        "Home or Draw (1X)": home_goals >= away_goals,
        "Away or Draw (X2)": away_goals >= home_goals,
        "Both teams to score — Yes": (
            home_goals > 0 and away_goals > 0
        ),
        "Both teams to score — No": (
            home_goals == 0 or away_goals == 0
        )
    }

    for line in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5):
        label = str(line)
        outcomes[f"Over {label} goals"] = total > line
        outcomes[f"Under {label} goals"] = total < line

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


def update_performance_tracker(new_picks, now):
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
            "date": date,
            "created_at": now.isoformat(),
            "kickoff": pick.get("kickoff"),
            "home": pick.get("home"),
            "away": pick.get("away"),
            "league": pick.get("league"),
            "market": pick.get("market"),
            "probability": pick.get("probability"),
            "expected_goals": pick.get("expected_goals"),
            "bookmaker": pick.get("bookmaker", PREMIER_BET_NAME),
            "market_availability": pick.get("market_availability", "NOT_VERIFIED"),
            "odds": pick.get("odds", "Not verified"),
            "status": "PENDING",
            "actual_score": None,
            "fixture_status": None,
            "settled_at": None
        }
        predictions.append(record)
        known_by_fixture[fixture_id] = record

    # Process oldest pending fixtures first, with a request cap to
    # keep daily use of the football API within reasonable limits.
    now_timestamp = now.timestamp()
    pending = sorted(
        [
            item for item in predictions
            if item.get("status") == "PENDING"
        ],
        key=lambda item: item.get("kickoff") or ""
    )

    lookups = 0
    for item in pending:
        if lookups >= MAX_RESULT_LOOKUPS_PER_RUN:
            break

        kickoff = item.get("kickoff")
        if not kickoff:
            continue

        try:
            kickoff_dt = datetime.fromisoformat(
                str(kickoff).replace("Z", "+00:00")
            )
            if kickoff_dt.tzinfo is None:
                kickoff_dt = kickoff_dt.replace(tzinfo=now.tzinfo)

            if kickoff_dt.timestamp() > now_timestamp:
                continue

        except (TypeError, ValueError):
            continue

        result = get_fixture_result(item.get("fixture_id"))
        lookups += 1

        if not result:
            continue

        fixture_status = result.get("status", "")
        item["fixture_status"] = fixture_status

        if fixture_status in {"CANC", "ABD", "AWD", "WO", "AET", "PEN"}:
            item["status"] = "VOID"
            item["settled_at"] = now.isoformat()
            continue

        if fixture_status not in FINAL_FIXTURE_STATUSES:
            continue

        home_goals = result.get("home_goals")
        away_goals = result.get("away_goals")

        if not isinstance(home_goals, int) or not isinstance(away_goals, int):
            continue

        outcome = evaluate_market(
            item.get("market", ""),
            home_goals,
            away_goals
        )

        if outcome is None:
            item["status"] = "VOID"
        else:
            item["status"] = "WON" if outcome else "LOST"

        item["actual_score"] = {
            "home": home_goals,
            "away": away_goals
        }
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
    print(f"Result lookups attempted: {lookups}")

    return tracker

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

    print("Downloading today's fixtures...")

    fixtures = get_today_fixtures(date)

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

    fixtures_skipped = 0
    teams_checked = set()

    form_cache = {}

    fixtures_to_analyze = fixtures[:MAX_FIXTURES]

    print("")
    print("Starting cross-competition analysis...")
    print("Using recent form from all available competitions...")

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

            probabilities = calculate_probabilities(
                home_xg,
                away_xg
            )

            diagnostic["fixtures_analyzed"] += 1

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

                "country": country,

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
                    "Last five completed matches across available competitions"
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
                    "Estimated using each team's last five "
                    "completed matches across available competitions. "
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
    # VERIFY MARKETS WITH PREMIER BET TANZANIA
    # --------------------------------------------------------

    picks, bookmaker_check = verify_picks_with_premier_bet(picks)

    # --------------------------------------------------------
    # RANK TOP THREE PICKS
    # --------------------------------------------------------

    picks.sort(
        key=lambda item: item["probability"],
        reverse=True
    )

    picks = picks[:4]

    # Save and update the persistent performance history.
    performance_tracker = update_performance_tracker(picks, now)

    # --------------------------------------------------------
    # DASHBOARD DATA
    # --------------------------------------------------------

    payload = {

        "generated_at": now.isoformat(),

        "date": date,

        "timezone": TIMEZONE,

        "fixtures_found": len(fixtures),

        "fixtures_analyzed": diagnostic["fixtures_analyzed"],

        "teams_form_checked": len(teams_checked),

        "teams_checked": len(teams_checked),

        "fixtures_skipped": fixtures_skipped,

        "picks": picks,

        "bookmaker_check": bookmaker_check,

        "diagnostics": diagnostic,

        "diagnostic_examples": examples,

        "notice": (
            "Probabilities are statistical model estimates, "
            "not guarantees. The model uses each team's last "
            "five completed matches across available competitions. "
            "Historical coverage and team-name matching may vary. "
            "Markets are checked against Premier Bet Tanzania when bookmaker odds are available through API-Football. Unverified markets are clearly labelled."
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
