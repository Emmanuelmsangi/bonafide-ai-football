# BONAFIDE AI Football Predictor (free starter)

This is a free, scheduled football-analysis dashboard using API-Football's free plan and GitHub Actions + GitHub Pages.

## What it does
- Fetches today's fixtures for the configured timezone.
- Analyzes up to the first 20 upcoming fixtures, checking the last five finished matches for each team's form (up to 40 team-form requests).
- Estimates 1X2, double-chance, goals and BTTS probabilities using a transparent Poisson model.
- Compares returned bookmaker prices and displays the highest available price for supported markets when the provider has them.
- Publishes the top three distinct fixtures to a simple web dashboard.
- Runs every day at 7:00 AM America/Chicago and can also be run manually.

## Free services
- API-Football free plan: currently 100 requests/day. Data coverage and odds availability vary by league and season.
- GitHub public repository, Actions and Pages.

## Setup (no programming required)
1. Create a free API-Football account at https://www.api-football.com/ and copy your API key from its dashboard.
2. Create a PUBLIC GitHub repository named `bonafide-ai-football`.
3. Upload all files and folders from this ZIP into the repository root. Keep the `.github/workflows/daily.yml` path intact. On Windows, extract the ZIP first, then use GitHub's **Add file → Upload files** and drag the extracted files/folders into the upload area. If GitHub does not accept the `.github` folder in the browser upload, create `.github/workflows` using **Add file → Create new file**, name it `.github/workflows/daily.yml`, and paste the contents from the extracted file.
4. In the repository, open **Settings → Secrets and variables → Actions → New repository secret**.
   - Name: `APISPORTS_KEY`
   - Secret: paste your API-Football key
   - Click **Add secret**.
5. Open **Settings → Pages**. Under **Build and deployment**, choose **GitHub Actions** as the source.
6. Open the **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
7. Select **BONAFIDE AI Daily Football Analysis**, click **Run workflow**, then **Run workflow** again.
8. Wait for the run to finish green. Open **Settings → Pages** to find your website link. It will look like `https://YOUR-USERNAME.github.io/bonafide-ai-football/`.

## Important
- Never put your API key in `docs/index.html`, `docs/data.json`, README, or any public file. It belongs only in GitHub Actions Secrets.
- The dashboard's published predictions are public because the repository is public. Do not add personal information.
- The free API plan is limited to 100 requests/day and 10 requests/minute. This workflow fetches all listed fixtures but analyzes up to the first 20 upcoming matches in detail to stay within the free request allowance. It may return fewer than three picks if reliable recent form or sufficiently strong probabilities are unavailable.
- Odds may be missing for some fixtures. The app will show "Not available" rather than invent odds.
- Predictions are estimates, not guarantees. This is not a betting system and it does not place bets.
- GitHub scheduled runs can be delayed. The manual **Run workflow** option is available.
- Public repositories with no activity for 60 days can have scheduled workflows disabled by GitHub; visit the repository and run the workflow or make a small update to keep it active.
