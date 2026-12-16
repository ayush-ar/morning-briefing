# Automated Daily Executive Morning Briefing

An automated intelligence pipeline that pulls daily business and international newspaper PDFs from Telegram channels, extracts top strategic stories via a multi-provider LLM cascade, generates an executive HTML briefing with a synthesized audio podcast, publishes to GitHub Pages, and sends push notifications via Telegram.

**Live Briefing:** [https://ayush-ar.github.io/morning-briefing/](https://ayush-ar.github.io/morning-briefing/)

---

## Architecture & Workflow

1. **Scheduled Trigger:** GitHub Actions runs daily at **11:00 AM IST** (`30 5 * * *` UTC) or manually via `workflow_dispatch`.
2. **Idempotency Guard:** Checks `docs/last_success.txt` to skip duplicate scheduled runs if today's briefing has already been generated.
3. **PDF Ingestion (`Telethon`):** Scans configured Telegram channels for morning Indian/FT editions (posted after midnight IST) and previous-evening US/UK editions (`NYT`, `WaPo`, `Guardian UK`). Falls back to a rolling 24-hour window during manual off-cycle runs.
4. **Extraction & Synthesis (`OpenAI SDK`):**
   - Extracts up to 14 pages per PDF using `PyMuPDF` (`fitz`).
   - Distills the top 5 strategic stories per paper and synthesizes a unified briefing + solo-host podcast script using a free-tier fallback cascade:
     1. Groq (`openai/gpt-oss-120b` → `qwen/qwen3.8-27b`)
     2. OpenRouter (`openrouter/free`)
     3. Google Gemini (`gemini-3.5-flash-lite`)
5. **Audio & Web Publishing (`edge-tts` + `GitHub Pages`):**
   - Converts the script to MP3 (`en-US-AvaNeural`, `+15%` rate) at `docs/today.mp3`.
   - Renders a responsive dark-mode webpage at `docs/index.html` and commits updates to `docs/`.
6. **Telegram Notifications:**
   - Sends a mobile push alert (on success or failure) via the **Telegram Bot API**.
   - Delivers the briefing summary and MP3 audio file directly to your Telegram **Saved Messages**.

---

## Tracked Publications

| Region / Desk | Editions Monitored |
| :--- | :--- |
| **India (Morning)** | Business Standard (Bengaluru / Delhi fallback), Economic Times (Bengaluru / Delhi fallback) |
| **Global Finance (Morning)** | Financial Times Asia, Financial Times US, Financial Times UK |
| **US & UK Press (Prior Evening)** | The New York Times, The Washington Post, The Guardian UK |

---

## Repository Structure

```text
├── .github/
│   └── workflows/
│       └── daily.yml         # GitHub Actions schedule, build, commit, and failure alert
├── docs/
│   ├── index.html            # Generated GitHub Pages web briefing
│   ├── today.mp3             # Generated daily podcast audio
│   └── last_success.txt      # YYYY-MM-DD (IST) marker to prevent duplicate scheduled runs
├── executive_prompt.txt      # Master system prompt defining briefing structure & tone
├── run_briefing.py           # Main ingestion, LLM cascade, TTS, and Telegram pipeline
└── README.md
