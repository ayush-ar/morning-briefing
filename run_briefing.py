import asyncio, os, re, shutil, sys, time, traceback, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession
from openai import OpenAI
import fitz
import edge_tts, markdown

load_dotenv()
API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION_STR = os.environ["TG_SESSION_STRING"]
IST = timezone(timedelta(hours=5, minutes=30))
SITE_URL = "https://ayush-ar.github.io/morning-briefing/"
HOST_NAME = "Daisy"

# Build free multi-provider cascade (Groq -> OpenRouter -> Gemini)
PROVIDERS = []
if os.environ.get("GROQ_API_KEY"):
    groq = OpenAI(api_key=os.environ["GROQ_API_KEY"], base_url="https://api.groq.com/openai/v1")
    PROVIDERS.append(("Groq GPT-OSS-120B", groq, "openai/gpt-oss-120b"))
    PROVIDERS.append(("Groq Qwen3.8-27B", groq, "qwen/qwen3.8-27b"))
if os.environ.get("OPENROUTER_API_KEY"):
    or_client = OpenAI(api_key=os.environ["OPENROUTER_API_KEY"], base_url="https://openrouter.ai/api/v1")
    PROVIDERS.append(("OpenRouter Free", or_client, "openrouter/free"))
if os.environ.get("GEMINI_API_KEY"):
    gem_client = OpenAI(api_key=os.environ["GEMINI_API_KEY"], base_url="https://generativelanguage.googleapis.com/v1beta/openai/")
    PROVIDERS.append(("Gemini 3.5 Flash-Lite", gem_client, "gemini-3.5-flash-lite"))

CHANNELS = [-1001973180464, -1002659230571, -1001904655818]
RULES = [
    ("Business Standard (Bengaluru)", r"\bbs\b.*bengaluru", ""),
    ("Business Standard (Delhi)", r"\bbs\b.*delhi", ""),
    ("Economic Times (Bengaluru)", r"\bet[-_\s]*(bangalore|bengaluru)", ""),
    ("Economic Times (Delhi)", r"\bet[-_\s]*delhi", ""),
    ("Financial Times Asia", r"\bft\s*asia\b", ""),
    ("Financial Times US", r"\bft\s*us\b", ""),
    ("Financial Times UK", r"\bft\s*uk\b", ""),
    ("The New York Times", r"(new[-_\s]*york[-_\s]*times|\bnyt\b)", "international"),
    ("The Washington Post", r"(washington[-_\s]*post|\bwapo\b)", ""),
    ("The Guardian UK", r"the\s*guardian\s*uk", "(g2|journal)"),
]
MORNING_PAPERS = ("Business Standard", "Economic Times", "Financial Times")

REFUSAL_MARKERS = (
    "i'm sorry, but i can't",
    "i’m sorry, but i can’t",
    "i cannot provide the full text",
    "i can't provide the full text",
    "copyrighted newspaper",
    "copyrighted material",
    "cannot reproduce copyrighted",
    "as an ai, i cannot",
)

def is_morning_edition(lbl):
    return lbl.startswith(MORNING_PAPERS)

def classify(name):
    fn = name.lower()
    for lbl, inc, exc in RULES:
        if re.search(inc, fn) and not (exc and re.search(exc, fn)):
            return lbl
    return None

def send_bot_push(message):
    bot_token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not bot_token or not chat_id:
        print("Telegram Bot push skipped: TG_BOT_TOKEN or TG_CHAT_ID secret is missing.")
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": message[:4096],
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status == 200:
                print("Telegram Bot push notification sent.")
                return True
            print(f"Telegram Bot push returned HTTP {resp.status}")
    except Exception as e:
        print("Telegram Bot push warning:", e)
    return False

async def notify_telegram(message, audio_path=None):
    send_bot_push(message)
    try:
        async with TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH) as tg:
            if audio_path and os.path.exists(audio_path):
                await tg.send_file("me", audio_path, caption=message[:1020])
            else:
                await tg.send_message("me", message[:4000])
    except Exception as e:
        print("Saved Messages notify warning:", e)

async def scan_channels(tg, morning_cutoff, night_cutoff):
    found = {}
    for cid in CHANNELS:
        async for msg in tg.iter_messages(cid, limit=60):
            if msg.date < night_cutoff:
                break
            if msg.file and msg.file.name and msg.file.name.lower().endswith(".pdf"):
                lbl = classify(msg.file.name)
                if not lbl or lbl in found:
                    continue
                if is_morning_edition(lbl) and msg.date < morning_cutoff:
                    continue
                if "Delhi" in lbl and lbl.replace("Delhi", "Bengaluru") in found:
                    continue
                dest = "./todays_papers/" + re.sub(r"[^a-zA-Z0-9._-]", "_", msg.file.name)
                print(f"Downloading [{lbl}]...")
                await msg.download_media(file=dest)
                found[lbl] = dest
                await asyncio.sleep(1.0)
    return found

async def fetch_papers():
    shutil.rmtree("./todays_papers", ignore_errors=True)
    os.makedirs("./todays_papers", exist_ok=True)
    now_ist = datetime.now(IST)
    today_start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    morning_cutoff = today_start_ist.astimezone(timezone.utc)
    night_cutoff = (today_start_ist - timedelta(hours=8)).astimezone(timezone.utc)

    async with TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH) as tg:
        found = await scan_channels(tg, morning_cutoff, night_cutoff)
        if not any(is_morning_edition(k) for k in found):
            print("No morning editions posted yet; falling back to rolling 24h window for immediate run...")
            rolling_24h = datetime.now(timezone.utc) - timedelta(hours=24)
            found = await scan_channels(tg, rolling_24h, rolling_24h)

    for b in ["Business Standard", "Economic Times"]:
        if f"{b} (Bengaluru)" in found and f"{b} (Delhi)" in found:
            del found[f"{b} (Delhi)"]
    core = ["Business Standard", "Economic Times", "Financial Times Asia",
            "Financial Times US", "Financial Times UK", "The New York Times",
            "The Washington Post", "The Guardian UK"]
    missing = [p for p in core if not any(k.startswith(p) for k in found)]
    return found, missing

def is_refusal(text):
    if not text or len(text.strip()) < 40:
        return True
    head = text.strip().lower()[:400]
    return any(marker in head for marker in REFUSAL_MARKERS)

def ask_llm(prompt_text):
    last_err = None
    for label, client, model in PROVIDERS:
        for attempt in range(2):
            try:
                res = client.chat.completions.create(
                    model=model,
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a senior macro and strategy research analyst writing original, "
                                "transformative executive commentary. Never reproduce full articles verbatim; "
                                "synthesize only high-level factual takeaways, numbers, and strategic implications."
                            ),
                        },
                        {"role": "user", "content": prompt_text},
                    ],
                    temperature=0.3,
                )
                out = res.choices[0].message.content or ""
                if is_refusal(out):
                    raise ValueError(f"Model returned safety/copyright refusal: {out[:120]}")
                return out
            except Exception as e:
                last_err = e
                print(f"{label} error ({str(e)[:120]}), retrying/switching...")
                if "refusal" in str(e).lower():
                    break
                time.sleep(8)
    raise last_err

def read_pdf_text(path, max_pages=14, max_chars=22000):
    doc = fitz.open(path)
    chunks = []
    for page in doc[:max_pages]:
        try:
            txt = page.get_text("text") or ""
            if txt.strip():
                chunks.append(txt)
        except Exception as e:
            print(f"Skipping unreadable page in {path}: {e}")
        if sum(len(c) for c in chunks) >= max_chars:
            break
    doc.close()
    return "\n".join(chunks)[:max_chars]

def extract_one(lbl, path, ed_date):
    print(f"Extracting {lbl} [{ed_date}]...")
    raw_notes = read_pdf_text(path)
    p = (
        f"Analyze the user-provided research clippings below attributed to {lbl} (Date: {ed_date}). "
        "Do NOT quote or reproduce any full articles. Write concise, original analytical notes for the top 5 "
        "strategic developments across capital flows, AI/tech, India Inc strategy, macro/RBI/Fed, geopolitics, or consumer shifts.\n"
        "For each item output ONLY:\n"
        f"- Source: {lbl} ({ed_date})\n"
        "- Theme / Topic (paraphrased in your own words)\n"
        "- Key Data & Figures\n"
        "- Strategic Signal (3 sentences of original analysis)\n\n"
        f"RAW RESEARCH CLIPPINGS:\n{raw_notes}"
    )
    return ask_llm(p)

def build_all(extracts, found_list, dated_list, missing):
    with open("executive_prompt.txt") as f:
        master = f.read()
    meta = f"INCLUDED ({len(dated_list)}): {', '.join(dated_list)}\nMISSING: {', '.join(missing) or 'None'}\n"
    briefing = ask_llm(f"{master}\n\n{meta}\n\nANALYST NOTES:\n{extracts}")
    time.sleep(10)
    now_ist = datetime.now(IST)
    day = now_ist.strftime("%A, %B %d")
    prev_day = (now_ist - timedelta(days=1)).strftime("%B %d")
    miss_txt = f"Note briefly that {', '.join(missing)} were not posted by press time." if missing else ""
    pod_p = (f"Convert the briefing below into a solo-host morning podcast script (like Mint Top of the Morning) hosted by {HOST_NAME}. "
             f"Start verbatim: 'Good morning, I'm {HOST_NAME}. It is {day}, and today's executive intelligence briefing "
             f"is distilled from {len(found_list)} editions: {', '.join(found_list)}.' "
             f"Note naturally that The New York Times, Washington Post, and Guardian reflect the {prev_day} evening press cycle while the Indian dailies and Financial Times editions are from this morning. {miss_txt} "
             f"Sign off warmly at the end as {HOST_NAME}. "
             "No markdown, bullets, or section letters. Spell out bps and crore rupees. 1500-1800 words.\n\n"
             f"BRIEFING:\n{briefing}")
    script = ask_llm(pod_p)
    return briefing, script

def render_html(now_str, dated_list, missing, briefing_md):
    ok_badges = "".join(
        f"<span class='badge ok'><span class='dot'></span>{p}</span>" for p in dated_list
    )
    ms_badges = "".join(
        f"<span class='badge miss'><span class='dot'></span>{p}</span>" for p in missing
    )
    body_html = markdown.markdown(briefing_md, extensions=["tables", "fenced_code"])
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Morning Intelligence Briefing • {HOST_NAME}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Newsreader:ital,opsz,wght@0,6..72,500;0,6..72,600;1,6..72,400&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg-base: #070b14;
    --card-bg: rgba(15, 23, 42, 0.72);
    --card-border: rgba(148, 163, 184, 0.14);
    --text-main: #e2e8f0;
    --text-muted: #94a3b8;
    --accent: #38bdf8;
    --accent-warm: #f59e0b;
    --ok-bg: rgba(16, 185, 129, 0.12);
    --ok-border: rgba(52, 211, 153, 0.3);
    --ok-text: #6ee7b7;
    --miss-bg: rgba(244, 63, 94, 0.1);
    --miss-border: rgba(251, 113, 133, 0.28);
    --miss-text: #fda4af;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    color: var(--text-main);
    background-color: var(--bg-base);
    background-image:
      radial-gradient(ellipse 80% 50% at 15% -10%, rgba(56, 189, 248, 0.16), transparent),
      radial-gradient(ellipse 65% 45% at 88% 8%, rgba(245, 158, 11, 0.10), transparent),
      radial-gradient(circle at 50% 100%, rgba(30, 41, 59, 0.65), transparent),
      linear-gradient(rgba(148, 163, 184, 0.03) 1px, transparent 1px),
      linear-gradient(90deg, rgba(148, 163, 184, 0.03) 1px, transparent 1px);
    background-size: 100% 100%, 100% 100%, 100% 100%, 36px 36px, 36px 36px;
    line-height: 1.68;
    padding: 24px 16px 64px;
  }}
  .wrap {{
    max-width: 780px;
    margin: 0 auto;
  }}
  .masthead {{
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    flex-wrap: wrap;
    gap: 12px;
    margin-bottom: 18px;
    padding: 0 4px;
  }}
  .kicker {{
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.14em;
    text-transform: uppercase;
    color: var(--accent);
    margin-bottom: 4px;
  }}
  .title {{
    font-family: 'Newsreader', Georgia, serif;
    font-size: clamp(26px, 4vw, 34px);
    font-weight: 600;
    margin: 0;
    color: #f8fafc;
    letter-spacing: -0.01em;
  }}
  .timestamp {{
    font-size: 13px;
    color: var(--text-muted);
    background: rgba(15, 23, 42, 0.6);
    border: 1px solid var(--card-border);
    padding: 6px 12px;
    border-radius: 999px;
  }}
  .player-card {{
    position: sticky;
    top: 12px;
    z-index: 20;
    background: rgba(11, 17, 32, 0.85);
    backdrop-filter: blur(16px);
    -webkit-backdrop-filter: blur(16px);
    border: 1px solid rgba(56, 189, 248, 0.24);
    box-shadow: 0 20px 40px -15px rgba(0, 0, 0, 0.65);
    border-radius: 16px;
    padding: 16px 18px;
    margin-bottom: 24px;
  }}
  .host-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 10px;
  }}
  .host-info {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .avatar {{
    width: 34px;
    height: 34px;
    border-radius: 50%;
    background: linear-gradient(135deg, #38bdf8, #818cf8);
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    font-size: 14px;
    color: #070b14;
    box-shadow: 0 0 16px rgba(56, 189, 248, 0.45);
  }}
  .host-name {{
    font-size: 14px;
    font-weight: 600;
    color: #f1f5f9;
  }}
  .host-sub {{
    font-size: 12px;
    color: var(--text-muted);
  }}
  .eq {{
    display: flex;
    align-items: flex-end;
    gap: 3px;
    height: 16px;
    opacity: 0.45;
    transition: opacity 0.2s ease;
  }}
  .eq.playing {{ opacity: 1; }}
  .eq span {{
    width: 3px;
    height: 5px;
    background: var(--accent);
    border-radius: 2px;
  }}
  .eq.playing span {{ animation: bounce 0.9s infinite ease-in-out; }}
  .eq.playing span:nth-child(2) {{ animation-delay: 0.15s; }}
  .eq.playing span:nth-child(3) {{ animation-delay: 0.3s; }}
  .eq.playing span:nth-child(4) {{ animation-delay: 0.45s; }}
  @keyframes bounce {{
    0%, 100% {{ height: 4px; }}
    50% {{ height: 16px; }}
  }}
  audio {{
    width: 100%;
    height: 38px;
    border-radius: 8px;
    margin-bottom: 12px;
    color-scheme: dark;
  }}
  .badges {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }}
  .badge {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 11.5px;
    font-weight: 500;
    padding: 3px 10px;
    border-radius: 999px;
  }}
  .badge .dot {{
    width: 6px;
    height: 6px;
    border-radius: 50%;
  }}
  .badge.ok {{
    background: var(--ok-bg);
    border: 1px solid var(--ok-border);
    color: var(--ok-text);
  }}
  .badge.ok .dot {{ background: #34d399; }}
  .badge.miss {{
    background: var(--miss-bg);
    border: 1px solid var(--miss-border);
    color: var(--miss-text);
  }}
  .badge.miss .dot {{ background: #fb7185; }}
  .article-card {{
    background: var(--card-bg);
    backdrop-filter: blur(10px);
    border: 1px solid var(--card-border);
    border-radius: 18px;
    padding: clamp(20px, 4vw, 34px);
    box-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  }}
  .article-card h1, .article-card h2, .article-card h3 {{
    font-family: 'Newsreader', Georgia, serif;
    color: #f8fafc;
    margin-top: 1.6em;
    margin-bottom: 0.5em;
    line-height: 1.3;
  }}
  .article-card h1:first-child, .article-card h2:first-child {{ margin-top: 0; }}
  .article-card h2 {{
    font-size: 22px;
    padding-bottom: 8px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.16);
    color: #7dd3fc;
  }}
  .article-card h3 {{
    font-size: 18px;
    color: #fcd34d;
  }}
  .article-card p {{ margin: 0.75em 0; color: #cbd5e1; }}
  .article-card strong {{ color: #f8fafc; }}
  .article-card ul, .article-card ol {{ padding-left: 20px; color: #cbd5e1; }}
  .article-card li {{ margin-bottom: 8px; }}
  .article-card blockquote {{
    margin: 16px 0;
    padding: 12px 16px;
    border-left: 3px solid var(--accent);
    background: rgba(56, 189, 248, 0.06);
    border-radius: 0 10px 10px 0;
    color: #e2e8f0;
  }}
  .article-card table {{
    width: 100%;
    border-collapse: collapse;
    margin: 18px 0;
    font-size: 14px;
    display: block;
    overflow-x: auto;
  }}
  .article-card th, .article-card td {{
    padding: 10px 12px;
    border: 1px solid rgba(148, 163, 184, 0.18);
    text-align: left;
  }}
  .article-card th {{
    background: rgba(30, 41, 59, 0.8);
    color: #f8fafc;
    font-weight: 600;
  }}
</style>
</head>
<body>
  <div class="wrap">
    <header class="masthead">
      <div>
        <div class="kicker">Executive Intelligence Dispatch</div>
        <h1 class="title">The Morning Briefing</h1>
      </div>
      <div class="timestamp">{now_str}</div>
    </header>

    <section class="player-card">
      <div class="host-row">
        <div class="host-info">
          <div class="avatar">D</div>
          <div>
            <div class="host-name">Hosted by {HOST_NAME}</div>
            <div class="host-sub">Daily Audio Synthesis • {len(dated_list)} Editions</div>
          </div>
        </div>
        <div class="eq" id="eq"><span></span><span></span><span></span><span></span></div>
      </div>
      <audio id="pod" controls src="today.mp3"></audio>
      <div class="badges">{ok_badges}{ms_badges}</div>
    </section>

    <main class="article-card">
      {body_html}
    </main>
  </div>
  <script>
    const pod = document.getElementById('pod');
    const eq = document.getElementById('eq');
    pod.addEventListener('play', () => eq.classList.add('playing'));
    pod.addEventListener('pause', () => eq.classList.remove('playing'));
    pod.addEventListener('ended', () => eq.classList.remove('playing'));
  </script>
</body>
</html>"""

async def run_pipeline():
    if not PROVIDERS:
        raise RuntimeError("Set at least one API key secret: GROQ_API_KEY, OPENROUTER_API_KEY, or GEMINI_API_KEY")
    found, missing = await fetch_papers()
    if not found:
        raise RuntimeError("No matching newspaper PDFs found in Telegram channels.")

    now_ist = datetime.now(IST)
    today_date = now_ist.strftime("%d %b %Y")
    prev_date = (now_ist - timedelta(days=1)).strftime("%d %b %Y")
    dated_list = [f"{lbl} ({today_date if is_morning_edition(lbl) else prev_date})" for lbl in found]
    print("Matched:", dated_list, "| Missing:", missing)

    parts = []
    for i, (lbl, path) in enumerate(found.items()):
        ed_date = today_date if is_morning_edition(lbl) else prev_date
        parts.append(extract_one(lbl, path, ed_date))
        if i < len(found) - 1:
            time.sleep(12)

    flist = list(found.keys())
    briefing, script = build_all("\n---\n".join(parts), flist, dated_list, missing)

    os.makedirs("./docs", exist_ok=True)
    mp3_path = "./docs/today.mp3"
    await edge_tts.Communicate(script, voice="en-US-AvaNeural", rate="+15%").save(mp3_path)

    now = now_ist.strftime("%d %b %Y • %I:%M %p IST")
    html = render_html(now, dated_list, missing, briefing)
    with open("./docs/index.html", "w") as f:
        f.write(html)
    with open("./docs/last_success.txt", "w") as f:
        f.write(now_ist.strftime("%Y-%m-%d"))

    summary_msg = (
        f"✅ Morning Briefing with {HOST_NAME} Ready ({now})\n"
        f"📰 Editions ({len(flist)}/8): {', '.join(flist)}\n"
        f"⚠️ Missing: {', '.join(missing) or 'None'}\n"
        f"🔗 Listen & Read: {SITE_URL}"
    )
    await notify_telegram(summary_msg, audio_path=mp3_path)
    print("\nDONE!")

async def main():
    try:
        await run_pipeline()
    except Exception as e:
        err_detail = traceback.format_exc()[-1200:]
        now = datetime.now(IST).strftime("%d %b %Y • %I:%M %p IST")
        fail_msg = f"❌ Morning Briefing FAILED ({now})\nReason: {e}\n\n{err_detail}"
        print(fail_msg)
        await notify_telegram(fail_msg)
        sys.exit(1)

asyncio.run(main())
