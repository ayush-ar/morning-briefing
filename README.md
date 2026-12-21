# The Morning Briefing — Automated Executive Intelligence Pipeline

A fully automated, zero-cost daily pipeline that synthesizes global macro, markets, and institutional strategy research into a concise **written executive briefing** and a **10–15 minute spoken audio dispatch** (hosted by **Daisy**).

**Live Edition:** [https://ayush-ar.github.io/morning-briefing/](https://ayush-ar.github.io/morning-briefing/)

---

## Sources Covered

* **Financial & Business Dailies:** *The Economic Times*, *Business Standard*, *Financial Times* (Asia, US & EU/UK), *The Wall Street Journal*, *The New York Times*, *The Guardian UK*
* **Institutional & Strategy Research:** Goldman Sachs, Morgan Stanley, J.P. Morgan, McKinsey & Company, BCG, Bain & Company

---

## Architecture & Engineering Highlights

* **Automated Ingestion & Cleaning:** Parses multi-edition global and domestic research inputs, strips formatting artifacts, and deduplicates overlapping content.
* **Multi-LLM Failover Cascade:** Routes extraction, synthesis, and scripting across **Groq**, **OpenRouter**, and **Gemini** APIs with automatic refusal detection and instant provider failover.
* **Dedicated Cross-Verification Pass:** Runs an independent fact-checking layer (`cross_verify_extracts()`) to reconcile conflicting figures—such as yields, FX, commodity prices, and policy anchors—across editions without injecting outside stories.
* **Broadcast-Ready Audio Generation:** Converts the verified memo into a natural-paced spoken script using **Edge-TTS** (`en-US-AvaNeural`, `+4%` rate) with custom normalization for financial abbreviations (`bps`, `crore`, currency markers).
* **Deterministic Scheduling:** Triggered daily at **11:00 AM IST** via external cron webhooks into GitHub Actions `workflow_dispatch`, using `concurrency` queueing to prevent overlapping collisions.
* **Zero-Cost Deployment:** Automatically publishes the dated MP3 (`YYYY-MM-DD_Executive_Briefing.mp3`) and responsive web player directly to **GitHub Pages**.

---

## Tech Stack

* **Orchestration:** Python 3.11 • GitHub Actions • External Cron Webhooks
* **LLM Layer:** Groq • OpenRouter • Gemini (OpenAI-compatible client)
* **Document & Audio Processing:** PyMuPDF • Edge-TTS • Markdown
* **Delivery:** GitHub Pages (HTML5 Web Audio Player)

---

## Schedule

* **Daily Trigger:** 11:00 AM IST (05:30 UTC)
* **Expected Delivery:** ~11:15–11:30 AM IST

---

*Built as an independent automation & AI orchestration project. Feedback and suggestions are welcome.*
