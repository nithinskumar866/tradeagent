# Hosting free: Streamlit Community Cloud + Supabase + GitHub Actions

| Part | Runs on (free) | Does |
|---|---|---|
| Dashboard | Streamlit Community Cloud | The same dashboard, behind a password |
| Database | Supabase (Postgres) | Trade log, prices, signals, events, your cash in hand |
| Daily scan | GitHub Actions | Weekdays 18:30 IST: new prices, scan, save results |

No card is needed for any of them. You sign in to all three with GitHub.

## 1. Create the database (Supabase)

1. Go to <https://supabase.com>, **Start your project**, and sign in with GitHub.
2. **New project**: name `tradeagent`, region **East US (North Virginia)**, plan **Free**.
   (Pick the US even though you're in India: only the Streamlit and GitHub servers talk to the
   database, and they are in the US. A Mumbai database would make each page several seconds slower.)
   Make up a **database password** of letters and numbers only (no `@ # / :`) and keep it.
3. When it's ready, click **Connect** at the top. Under **Session pooler** copy the URI. It looks like
   `postgresql://postgres.abcdefgh:[YOUR-PASSWORD]@aws-0-us-east-1.pooler.supabase.com:5432/postgres`.
   Replace `[YOUR-PASSWORD]` with your password. This full line is your **database URL**. Keep it secret:
   it gives full access to your data.

## 2. Copy your data from this PC

In PowerShell, in the project folder:

```powershell
$env:SWING_AGENT_DATABASE_URL = "postgresql://postgres.abcdefgh:yourpassword@aws-0-us-east-1.pooler.supabase.com:5432/postgres"
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python scripts\copy_to_postgres.py
.venv\Scripts\python swing.py capital
```

The last line should show the same cash in hand as on your PC. Then close that PowerShell window, so
later commands on this PC go back to the local database.

## 3. Turn on the daily scan (GitHub)

1. On GitHub, open the repository → **Settings → Secrets and variables → Actions → New repository secret**.
   Name `SWING_AGENT_DATABASE_URL`, value: your database URL.
2. **Actions** tab → **Daily scan** → **Run workflow**. After a few minutes it should be green.

From then on it runs every weekday at 18:30 IST (GitHub sometimes starts it a few minutes late).

## 4. Put the dashboard online (Streamlit)

1. Go to <https://share.streamlit.io> and sign in with GitHub.
2. **Create app → Deploy a public app from GitHub**:
   repository `nithinskumar866/tradeagent`, branch `main`, main file `app.py`, and pick an app URL.
3. **Advanced settings**: Python **3.12**. In **Secrets** paste (with your values):

   ```toml
   SWING_AGENT_DATABASE_URL = "postgresql://postgres.abcdefgh:yourpassword@aws-0-us-east-1.pooler.supabase.com:5432/postgres"
   APP_PASSWORD = "a long password you will type to open the dashboard"
   ```

4. **Deploy**. Open `https://<your-app>.streamlit.app` and sign in with `APP_PASSWORD`.

Every push to `main` on GitHub updates the app by itself.

## Good to know

- **Use only the online dashboard from now on.** Trades you log on this PC's local copy are not sent online.
  (To start over from the PC: `copy_to_postgres.py --replace`.)
- **Sleep:** the free app sleeps when nobody opens it for a while. The first visit then shows
  "wake up" and takes about 30 seconds.
- **Supabase pauses** free projects after a week with no activity. The daily scan keeps it active. If it
  is paused anyway, click **Restore** in Supabase.
- **GitHub stops scheduled runs** in a public repository after 60 days without any commit. GitHub emails
  you first; click **Enable workflow** on the Actions tab, or push any change.
- **Saved backtests** (Backtest page) live on the app's temporary disk and disappear when it restarts.
- **Yahoo** sometimes refuses downloads from cloud servers. If the daily scan or "Update data now" fails
  because of downloads, try again later.
- **Settings:** your cash in hand is saved in the database. Other settings come from `config.yaml` in the
  repository: change it there, commit and push.
- Change the password: edit `APP_PASSWORD` in the app's **Settings → Secrets** on Streamlit.
