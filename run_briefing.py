import asyncio, os, re, shutil, time
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession
from openai import OpenAI
from pypdf import PdfReader
import edge_tts, markdown

load_dotenv()
API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION_STR = os.environ["TG_SESSION_STRING"]
IST = timezone(timedelta(hours=5, minutes=30))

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

def is_morning_edition(lbl):
    return lbl.startswith(MORNING_PAPERS)

def classify(name):
    fn = name.lower()
    for lbl, inc, exc in RULES:
        if re.search(inc, fn) and not (exc and re.search(exc, fn)):
            return lbl
    return None

async def fetch_papers():
    shutil.rmtree("./todays_papers", ignore_errors=True)
    os.makedirs("./todays_papers", exist_ok=True)
    now_ist = datetime.now(IST)
    today_start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    # Morning editions (Indian + FT): uploaded today (12:00 AM IST onward, before 11 AM run)
    morning_cutoff = today_start_ist.astimezone(timezone.utc)
    # Night-before editions (NYT, WaPo, Guardian): uploaded ~10-11 PM IST previous night (4:00 PM IST yesterday onward)
    night_cutoff = (today_start_ist - timedelta(hours=8)).astimezone(timezone.utc)

    found = {}
    async with TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH) as tg:
        for cid in CHANNELS:
            async for msg in tg.iter_messages(cid, limit=60):
                if msg.date < night_cutoff:
                    break
                if msg.file and msg.file.name and msg.file.name.lower().endswith(".pdf"):
                    lbl = classify(msg.file.name)
                    if not lbl or lbl in found:
                        continue
                    # Skip yesterday's morning editions; only accept today's morning upload
                    if is_morning_edition(lbl) and msg.date < morning_cutoff:
                        continue
                    if "Delhi" in lbl and lbl.replace("Delhi", "Bengaluru") in found:
                        continue
                    dest = "./todays_papers/" + re.sub(r"[^a-zA-Z0-9._-]", "_", msg.file.name)
                    print(f"Downloading [{lbl}]...")
                    await msg.download_media(file=dest)
                    found[lbl] = dest
                    await asyncio.sleep(1.0)
    for b in ["Business Standard", "Economic Times"]:
        if f"{b} (Bengaluru)" in found and f"{b} (Delhi)" in found:
            del found[f"{b} (Delhi)"]
    core = ["Business Standard", "Economic Times", "Financial Times Asia",
            "Financial Times US", "Financial Times UK", "The New York Times",
            "The Washington Post", "The Guardian UK"]
    missing = [p for p in core if not any(k.startswith(p) for k in found)]
    return found, missing

def ask_llm(prompt_text):
    last_err = None
    for label, client, model in PROVIDERS:
        for attempt in range(2):
            try:
                res = client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": prompt_text}],
                    temperature=0.3,
                )
                return res.choices[0].message.content
