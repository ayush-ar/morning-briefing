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
                    break  # Immediately switch to next provider instead of retrying the refusing model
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
    pod_p = (f"Convert the briefing below into a solo-host morning podcast script (like Mint Top of the Morning). "
             f"Start verbatim: 'Good morning. It is {day}. Today's executive intelligence briefing "
             f"is distilled from {len(found_list)} editions: {', '.join(found_list)}.' "
             f"Note naturally that The New York Times, Washington Post, and Guardian reflect the {prev_day} evening press cycle while the Indian dailies and Financial Times editions are from this morning. {miss_txt} "
             "No markdown, bullets, or section letters. Spell out bps and crore rupees. 1500-1800 words.\n\n"
             f"BRIEFING:\n{briefing}")
    script = ask_llm(pod_p)
    return briefing, script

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
    ok = "".join(f"<span style='background:#102a21;color:#34d399;padding:3px 8px;border-radius:99px;font-size:12px;margin-right:5px'>✓ {p}</span>" for p in dated_list)
    ms = "".join(f"<span style='background:#2d1619;color:#f87171;padding:3px 8px;border-radius:99px;font-size:12px;margin-right:5px'>✕ {p}</span>" for p in missing)
    body = markdown.markdown(briefing, extensions=["tables"])
    html = f"<html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>Briefing</title></head><body style='font-family:sans-serif;max-width:740px;margin:auto;padding:20px;background:#0d1017;color:#e5e7eb;line-height:1.6'><div style='position:sticky;top:8px;background:#161b26;padding:14px;border-radius:12px;border:1px solid #2a3346'><div style='font-size:12px;color:#94a3b8'>{now}</div><audio controls src='today.mp3' style='width:100%;margin:8px 0'></audio><div>{ok}{ms}</div></div>{body}</body></html>"
    with open("./docs/index.html", "w") as f:
        f.write(html)
    with open("./docs/last_success.txt", "w") as f:
        f.write(now_ist.strftime("%Y-%m-%d"))

    summary_msg = (
        f"✅ Morning Briefing Ready ({now})\n"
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
