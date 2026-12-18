# Gujarat Renewable Energy Regulatory Monitor

Automated cloud-hosted monitor for Gujarat & Central renewable energy circulars, orders, regulations, and tenders (GERC, GUVNL, GEDA, GETCO, SLDC, UGVCL, DGVCL, MGVCL, PGVCL, Gujarat EPD, MNRE, CEA, MoP).

Runs on **GitHub Actions** every 15 minutes (`7,22,37,52 * * * *`), extracts PDF text (with OCR fallback for scanned PDFs), analyzes regulatory impact using **Google Gemini**, and sends immediate **Gmail** alerts plus a consolidated **6 PM IST** daily digest and health check.

## Project Structure

- `.github/workflows/monitor.yml` — Scheduled 15-minute GitHub Actions workflow + manual `workflow_dispatch`
- `sources.json` — Monitored government websites and priority levels
- `database.json` — Tracked document hashes, revision history, digest queue, and health stats
- `monitor/crawler.py` — Link discovery, pagination, date extraction, content-hash deduplication, and revision detection
- `monitor/document_reader.py` — PDF text extraction (`pypdf`) with OCR fallback (`pytesseract` + `pdf2image`)
- `monitor/ai_analyzer.py` — Conditional Gemini AI classification, business-impact analysis, and clause diffing for revisions
- `monitor/email_sender.py` — Gmail SMTP alerts, daily digest, and daily health check
- `monitor/main.py` — Main orchestrator with failed-notification retry queue and `--bootstrap` mode

## Setup Instructions

### 1. Configure GitHub Secrets
In your GitHub repository, go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret | Description |
| :--- | :--- |
| `GEMINI_API_KEY` | Free-tier API key from Google AI Studio |
| `EMAIL_SENDER` | Gmail address used to send alerts |
| `EMAIL_PASSWORD` | 16-character Gmail App Password (requires 2-Step Verification) |
| `EMAIL_RECEIVER` | Destination email address(es), comma-separated if multiple |

### 2. Recommended First Run (Bootstrap)
To avoid flooding your inbox with historical PDFs on the very first run:
1. Go to **Actions → Gujarat Energy Regulatory Monitor → Run workflow**.
2. Set **bootstrap** to `true` and click **Run workflow**.
3. This seeds `database.json` with all currently listed documents without sending alert emails. Every subsequent 15-minute run will alert only on **new** or **amended** documents.

### 3. Local Testing
```bash
python3 -m unittest discover -s tests -v
```
