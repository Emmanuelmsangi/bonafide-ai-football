# BONAFIDE AI Football Predictor

A free automated football-analysis dashboard powered by GitHub Actions and GitHub Pages.

## What the current system does

- Collects the day's upcoming fixtures from SportStatsAPI and PitchAPI, then merges duplicate fixtures.
- Scans up to 500 fixtures across available competitions.
- Uses each team's **last five completed matches** before the fixture date, including available cross-competition history.
- Calculates goal expectations and market probabilities using the existing Poisson model.
- Ranks eligible selections by probability and publishes up to the **top five strongest picks across all scanned competitions**.
- Does not force five picks: fixtures without enough reliable history or picks below the configured probability threshold are excluded.
- Maintains a performance tracker and publishes the dashboard automatically.

## Data sources and secrets

The GitHub Actions workflow reads API keys from repository secrets. Never put API keys in public files.

Required secrets:
- `SPORTSTATS_API_KEY` — SportStatsAPI access, including its fixture/results feed.
- `PITCHAPI_KEY` — PitchAPI fixture discovery.

Historical team form is loaded from the open-matchday results dataset. Coverage varies by competition and team, so some fixtures may be skipped when five valid historical matches cannot be matched.

## Run the system

1. Open the repository's **Settings → Secrets and variables → Actions**.
2. Confirm both secrets above exist and contain valid keys.
3. Open **Actions → BONAFIDE AI Daily Football Analysis**.
4. Select **Run workflow** to start a manual analysis.
5. Wait for the workflow to finish successfully. The workflow publishes the dashboard through GitHub Pages.

Dashboard: https://emmanuelmsangi.github.io/bonafide-ai-football/

## Important notes

- The last-five rule is enforced in the analysis code. A team must have five completed matches dated before the fixture date.
- PitchAPI currently expands fixture discovery; SportStatsAPI remains the feed used by the performance tracker to settle recorded predictions.
- Historical competition coverage and team-name matching affect how many fixtures can be analyzed.
- Odds are not invented when unavailable. Predictions are estimates, not guarantees, and the app does not place bets.
- GitHub scheduled runs may be delayed; the workflow can also be started manually.
