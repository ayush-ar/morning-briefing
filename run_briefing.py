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
