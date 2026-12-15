import asyncio, os, re, shutil, time
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession
from google import genai
import edge_tts, markdown

load_dotenv()
API_ID = int(os.environ["TG_API_ID"])
API_HASH = os.environ["TG_API_HASH"]
SESSION_STR = os.environ["TG_SESSION_STRING"]
client_ai = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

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
MODEL = "gemini-4-hydrogen"

def classify(name):
    fn = name.lower()
    for lbl, inc, exc in RULES:
        if re.search(inc, fn) and not (exc and re.search(exc, fn)):
            return lbl
    return None

async def fetch_papers():
    shutil.rmtree("./todays_papers", ignore_errors=True)
    os.makedirs("./todays_papers", exist_ok=True)
    found, cutoff = {}, datetime.now(timezone.utc) - timedelta(hours=24)
    async with TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH) as tg:
        for cid in CHANNELS:
            async for msg in tg.iter_messages(cid, limit=60):
                if msg.date < cutoff:
                    break
                if msg.file and msg.file.name and msg.file.name.lower().endswith(".pdf"):
                    lbl = classify(msg.file.name)
                    if lbl and lbl not in found:
                        if "Delhi" in lbl and lbl.replace("Delhi", "Bengaluru") in found:
                            continue
                        dest = "./todays_papers/" + re.sub(r"[^a-zA-Z0-9._-]", "_", msg.file.name)
                        print(f"Downloading [{lbl}]...")
                        await msg.download_media(file=dest)
                        found[lbl] = dest
                        await asyncio.sleep(1.5)
    for b in ["Business Standard", "Economic Times"]:
        if f"{b} (Bengaluru)" in found and f"{b} (Delhi)" in found:
            del found[f"{b} (Delhi)"]
    core = ["Business Standard", "Economic Times", "Financial Times Asia",
            "Financial Times US", "Financial Times UK", "The New York Times",
            "The Washington Post", "The Guardian UK"]
    missing = [p for p in core if not any(k.startswith(p) for k in found)]
    return found, missing

def ask_gemini(contents, preferred=MODEL):
    cascade = [preferred, "gemini-3.8-flash", "gemini-3.5-flash-lite"]
    # Remove duplicates while preserving order
    models = list(dict.fromkeys(cascade))
    last_err = None
    for m in models:
        for attempt in range(2):
            try:
                return client_ai.models.generate_content(model=m, contents=contents)
            except Exception as e:
                last_err = e
                if "503" in str(e) or "429" in str(e):
                    print(f"{m} busy, switching/retrying in 10s...")
                    time.sleep(10)
                else:
                    break
    raise last_err
                
def extract_one(lbl, path):
    print(f"Extracting {lbl}...")
    up = client_ai.files.upload(file=path)
    p = (f"Analyst reading {lbl}. Extract ONLY top 5 strategic stories on capital flows, "
         "AI/tech, India Inc strategy, macro/RBI/Fed, geopolitics, or consumer shifts. "
         "Output Source, Headline, Key Data, and Strategic Signal (3 sentences).")
    res = ask_gemini([up, p], preferred="gemini-3.5-flash-lite")
    client_ai.files.delete(name=up.name)
    return res.text

def build_all(extracts, found_list, missing):
    with open("executive_prompt.txt") as f:
        master = f.read()
    meta = f"INCLUDED ({len(found_list)}): {', '.join(found_list)}\nMISSING: {', '.join(missing) or 'None'}\n"
    briefing = ask_gemini([master, meta, extracts]).text
    time.sleep(15)
    day = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%A, %B %d")
    miss_txt = f"Note briefly that {', '.join(missing)} were not posted by press time." if missing else ""
    pod_p = (f"Convert to a solo-host morning podcast script (like Mint Top of the Morning). "
             f"Start verbatim: 'Good morning. It is {day}. Today's executive intelligence briefing "
             f"is distilled from {len(found_list)} editions: {', '.join(found_list)}.' {miss_txt} "
             "No markdown, bullets, or section letters. Spell out bps and crore rupees. 1500-1800 words.")
    script = ask_gemini([pod_p, briefing]).text
    return briefing, script
    
async def main():
    found, missing = await fetch_papers()
    if not found:
        print("No papers found.")
        return
    print("Matched:", list(found.keys()), "| Missing:", missing)
    parts = []
    for i, (lbl, path) in enumerate(found.items()):
        parts.append(extract_one(lbl, path))
        if i < len(found) - 1:
            time.sleep(15)
    flist = list(found.keys())
    briefing, script = build_all("\n---\n".join(parts), flist, missing)
    os.makedirs("./docs", exist_ok=True)
    await edge_tts.Communicate(script, voice="en-US-AvaNeural", rate="+15%").save("./docs/today.mp3")
    now = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%d %b %Y • %I:%M %p IST")
    ok = "".join(f"<span style='background:#102a21;color:#34d399;padding:3px 8px;border-radius:99px;font-size:12px;margin-right:5px'>✓ {p}</span>" for p in flist)
    ms = "".join(f"<span style='background:#2d1619;color:#f87171;padding:3px 8px;border-radius:99px;font-size:12px;margin-right:5px'>✕ {p}</span>" for p in missing)
    body = markdown.markdown(briefing, extensions=["tables"])
    html = f"<html><head><meta name='viewport' content='width=device-width,initial-scale=1'><title>Briefing</title></head><body style='font-family:sans-serif;max-width:740px;margin:auto;padding:20px;background:#0d1017;color:#e5e7eb;line-height:1.6'><div style='position:sticky;top:8px;background:#161b26;padding:14px;border-radius:12px;border:1px solid #2a3346'><div style='font-size:12px;color:#94a3b8'>{now}</div><audio controls src='today.mp3' style='width:100%;margin:8px 0'></audio><div>{ok}{ms}</div></div>{body}</body></html>"
    with open("./docs/index.html", "w") as f:
        f.write(html)
    print("\nDONE! Run: open docs/index.html")

asyncio.run(main())
