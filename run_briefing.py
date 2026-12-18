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

# Free multi-provider cascade (Groq -> OpenRouter -> Gemini)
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

# Known channel IDs + automatic name matching for all 5 requested Telegram groups
FALLBACK_CHANNEL_IDS = [-1001973180464, -1002659230571, -1001904655818]
TARGET_GROUP_KEYWORDS = [
    "economic times",
    "international newspapers",
    "business standard",
]

# Strict Source Allowlist (WSJ included, WaPo removed; consulting & IB research included)
RULES = [
    ("Business Standard (Bengaluru)", r"\bbs\b.*(bengaluru|bangalore)|business\s*standard.*(bengaluru|bangalore)", ""),
    ("Business Standard (Delhi)", r"\bbs\b.*delhi|business\s*standard.*delhi", ""),
    ("Business Standard", r"(\bbs\b|business\s*standard)", ""),
    ("Economic Times (Bengaluru)", r"\bet[-_\s]*(bangalore|bengaluru)|economic\s*times.*(bangalore|bengaluru)", ""),
    ("Economic Times (Delhi)", r"\bet[-_\s]*delhi|economic\s*times.*delhi", ""),
    ("Economic Times", r"(\bet\b|economic\s*times)", ""),
    ("Financial Times Asia", r"\bft[-_\s]*asia\b|financial\s*times.*asia", ""),
    ("Financial Times US", r"\bft[-_\s]*us\b|financial\s*times.*us", ""),
    ("Financial Times EU/UK", r"\bft[-_\s]*(eu|europe|uk)\b|financial\s*times.*(eu|europe|uk)", ""),
    ("The New York Times", r"(new[-_\s]*york[-_\s]*times|\bnyt\b)", "international"),
    ("The Wall Street Journal", r"(wall[-_\s]*street[-_\s]*journal|\bwsj\b)", ""),
    ("The Guardian UK", r"the\s*guardian(\s*uk)?", "(g2|journal)"),
    # Investment Banking & Consulting Research Allowlist
    ("Goldman Sachs Research", r"goldman\s*sachs", ""),
    ("Morgan Stanley Research", r"morgan\s*stanley", ""),
    ("J.P. Morgan Research", r"(j\.?p\.?\s*morgan|jpmorgan)", ""),
    ("McKinsey Research", r"mckinsey", ""),
    ("BCG Research", r"\bbcg\b|boston\s*consulting", ""),
    ("Bain Research", r"\bbain\b", ""),
]

CORE_NEWSPAPERS = [
    "Business Standard",
    "Economic Times",
    "Financial Times Asia",
    "Financial Times US",
    "Financial Times EU/UK",
    "The New York Times",
    "The Wall Street Journal",
    "The Guardian UK",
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

async def resolve_target_chats(tg):
    """Dynamically locates all requested Telegram groups by title, plus fallback IDs."""
    chats = {}
    async for dialog in tg.iter_dialogs():
        title_low = (dialog.name or "").lower()
        if any(kw in title_low for kw in TARGET_GROUP_KEYWORDS):
            chats[dialog.id] = (dialog.entity, dialog.name)
            print(f"Discovered Telegram group: '{dialog.name}' (id={dialog.id})")
    for cid in FALLBACK_CHANNEL_IDS:
        if cid not in chats:
            try:
                ent = await tg.get_entity(cid)
                chats[cid] = (ent, getattr(ent, "title", str(cid)))
            except Exception as e:
                print(f"Skipping fallback ID {cid}: {e}")
    return list(chats.values())

async def scan_channels(tg, target_chats, cutoff_utc):
    found = {}
    delivery_log = []
    for entity, chat_name in target_chats:
        try:
            async for msg in tg.iter_messages(entity, limit=80):
                if msg.date < cutoff_utc:
                    break
                if msg.file and msg.file.name and msg.file.name.lower().endswith(".pdf"):
                    lbl = classify(msg.file.name)
                    if not lbl:
                        continue
                    msg_ist = msg.date.astimezone(IST).strftime("%d %b %I:%M %p IST")
                    delivery_log.append(f"{lbl} <- {chat_name} @ {msg_ist}")
                    if lbl in found:
                        continue
                    if "Delhi" in lbl and lbl.replace("Delhi", "Bengaluru") in found:
                        continue
                    dest = "./todays_papers/" + re.sub(r"[^a-zA-Z0-9._-]", "_", msg.file.name)
                    print(f"Downloading [{lbl}] from '{chat_name}' (delivered {msg_ist})...")
                    await msg.download_media(file=dest)
                    found[lbl] = dest
                    await asyncio.sleep(1.0)
        except Exception as e:
            print(f"Error scanning '{chat_name}': {e}")

    if delivery_log:
        print("\n--- Telegram PDF Delivery Times (IST) ---")
        for line in delivery_log[:25]:
            print(" ", line)
        print("-----------------------------------------\n")
    return found

async def fetch_papers():
    shutil.rmtree("./todays_papers", ignore_errors=True)
    os.makedirs("./todays_papers", exist_ok=True)
    # 30-hour window catches both morning editions and international PDFs delivered late/early morning
    cutoff_30h = datetime.now(timezone.utc) - timedelta(hours=30)

    async with TelegramClient(StringSession(SESSION_STR), API_ID, API_HASH) as tg:
        target_chats = await resolve_target_chats(tg)
        print(f"Scanning {len(target_chats)} Telegram groups/channels...")
        found = await scan_channels(tg, target_chats, cutoff_30h)

    # Prefer regional Bengaluru edition over Delhi / generic duplicates
    for base in ["Business Standard", "Economic Times"]:
        if f"{base} (Bengaluru)" in found:
            found.pop(f"{base} (Delhi)", None)
            found.pop(base, None)
        elif f"{base} (Delhi)" in found:
            found.pop(base, None)

    missing = [p for p in CORE_NEWSPAPERS if not any(k.startswith(p) for k in found)]
    return found, missing

def is_refusal(text):
    if not text or len(text.strip()) < 40:
        return True
    head = text.strip().lower()[:400]
    return any(marker in head for marker in REFUSAL_MARKERS)

def ask_llm(prompt_text, max_tokens=4096):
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
                    max_tokens=max_tokens,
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

def deduplicate_paragraphs(text):
    seen = set()
    cleaned = []
    for block in re.split(r"\n{2,}", text):
        norm = re.sub(r"\s+", " ", block).strip().lower()
        if len(norm) > 25 and norm in seen:
            continue
        if norm:
            seen.add(norm)
            cleaned.append(block.strip())
    return "\n\n".join(cleaned)

def read_pdf_text(path, max_pages=14, max_chars=22000):
    doc = fitz.open(path)
    chunks = []
    for page in doc[:max_pages]:
        try:
            txt = page.get_text("text") or ""
            # Clean hyphenated line-breaks and excess whitespace from PyMuPDF
            txt = re.sub(r"-\n(\w)", r"\1", txt)
            txt = re.sub(r"(?<!\n)\n(?!\n)", " ", txt)
            txt = re.sub(r"[ \t]+", " ", txt).strip()
            if txt:
                chunks.append(txt)
        except Exception as e:
            print(f"Skipping unreadable page in {path}: {e}")
        if sum(len(c) for c in chunks) >= max_chars:
            break
    doc.close()
    return deduplicate_paragraphs("\n\n".join(chunks))[:max_chars]

def normalize_for_tts(script):
    """Cleans markdown remnants, spells out financial abbreviations, and prevents abrupt cutoffs."""
    s = re.sub(r"[#*`_>~]+", "", script)
    s = re.sub(r"\b(\d+)\s*bps\b", r"\1 basis points", s, flags=re.IGNORECASE)
    s = re.sub(r"\bRs\.?\s*", "rupees ", s)
    s = re.sub(r"\bcr\b", "crore", s, flags=re.IGNORECASE)
    s = re.sub(r"\blakh\b", "lakh", s, flags=re.IGNORECASE)
    s = re.sub(r"\s{2,}", " ", s).strip()
    if s and s[-1] not in ".!?":
        s += "."
    if "see you tomorrow" not in s.lower():
        s += f" That wraps up today's dispatch. Stay sharp out there—I'm {HOST_NAME}, and I'll see you tomorrow."
    return s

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
    return ask_llm(p, max_tokens=2048)

def cross_verify_extracts(raw_extracts):
    """Dedicated fact-checking pass enforcing cross-edition consistency without adding outside stories."""
    print("Running dedicated cross-verification pass...")
    verify_prompt = (
        "You are a fact-checking editor performing a strict cross-verification pass on the analyst notes below.\n"
        "Rules:\n"
        "1. Do NOT add any new stories from outside sources.\n"
        "2. Verify every number, percentage, date, index level, bond yield, commodity price (gold/silver), "
        "and policy anchor (such as RBI repo rate levels or India-EU FTA export coverage figures) for internal "
        "and cross-edition consistency.\n"
        "3. If two editions report conflicting figures for the same metric, explicitly flag the range and reconcile "
        "using the most recent/authoritative note present in the text.\n"
        "4. Return the complete, cleaned, cross-verified analyst notes ready for final executive synthesis.\n\n"
        f"ANALYST NOTES TO VERIFY:\n{raw_extracts}"
    )
    return ask_llm(verify_prompt, max_tokens=4096)

def build_all(extracts, dated_list, missing):
    with open("executive_prompt.txt") as f:
        master = f.read()
    meta = f"INCLUDED ({len(dated_list)}): {', '.join(dated_list)}\nMISSING: {', '.join(missing) or 'None'}\n"
    briefing = ask_llm(f"{master}\n\n{meta}\n\nVERIFIED ANALYST NOTES:\n{extracts}", max_tokens=4096)
    briefing = deduplicate_paragraphs(briefing)
    time.sleep(10)

    now_ist = datetime.now(IST)
    day = now_ist.strftime("%A, %B %d")
    pod_p = (
        f"Convert the briefing below into a crisp solo-host morning podcast script hosted by {HOST_NAME}.\n"
        f"STRICT SPOKEN STYLE RULES:\n"
        f"1. Start verbatim: 'Good morning, I'm {HOST_NAME}. It is {day}. Here is what matters most in the global markets and strategy today.'\n"
        "2. DO NOT spell out, list, or read aloud the names of newspapers or sources (no saying Business Standard, Economic Times, FT, NYT, WSJ, Guardian, etc.)—blend the insights seamlessly as one authoritative briefing.\n"
        "3. Write in natural broadcast pacing with short, punchy 12 to 20 word spoken sentences.\n"
        "4. Spell out 'basis points' instead of 'bps' and 'crore rupees' instead of 'cr'. No markdown, bullets, or section letters.\n"
        "5. End with one sharp, thought-provoking takeaway line about what to watch next, then close warmly with: "
        f"'I'm {HOST_NAME}—have a focused day ahead, and I'll see you tomorrow.'\n"
        "6. Target 1300 to 1600 words so the ending is never cut off.\n\n"
        f"BRIEFING:\n{briefing}"
    )
    raw_script = ask_llm(pod_p, max_tokens=4096)
    script = normalize_for_tts(raw_script)
    return briefing, script

def render_html(now_str, dated_list, missing, briefing_md, audio_filename):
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
  .wrap {{ max-width: 780px; margin: 0 auto; }}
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
  .host-row {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 10px; }}
  .host-info {{ display: flex; align-items: center; gap: 10px; }}
  .avatar {{
    width: 34px; height: 34px; border-radius: 50%;
    background: linear-gradient(135deg, #38bdf8, #818cf8);
    display: flex; align-items: center; justify-content: center;
    font-weight: 700; font-size: 14px; color: #070b14;
    box-shadow: 0 0 16px rgba(56, 189, 248, 0.45);
  }}
  .host-name {{ font-size: 14px; font-weight: 600; color: #f1f5f9; }}
  .host-sub {{ font-size: 12px; color: var(--text-muted); }}
  .eq {{ display: flex; align-items: flex-end; gap: 3px; height: 16px; opacity: 0.45; transition: opacity 0.2s ease; }}
  .eq.playing {{ opacity: 1; }}
  .eq span {{ width: 3px; height: 5px; background: var(--accent); border-radius: 2px; }}
  .eq.playing span {{ animation: bounce 0.9s infinite ease-in-out; }}
  .eq.playing span:nth-child(2) {{ animation-delay: 0.15s; }}
  .eq.playing span:nth-child(3) {{ animation-delay: 0.3s; }}
  .eq.playing span:nth-child(4) {{ animation-delay: 0.45s; }}
  @keyframes bounce {{ 0%, 100% {{ height: 4px; }} 50% {{ height: 16px; }} }}
  audio {{ width: 100%; height: 38px; border-radius: 8px; margin-bottom: 12px; color-scheme: dark; }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .badge {{ display: inline-flex; align-items: center; gap: 6px; font-size: 11.5px; font-weight: 500; padding: 3px 10px; border-radius: 999px; }}
  .badge .dot {{ width: 6px; height: 6px; border-radius: 50%; }}
  .badge.ok {{ background: var(--ok-bg); border: 1px solid var(--ok-border); color: var(--ok-text); }}
  .badge.ok .dot {{ background: #34d399; }}
  .badge.miss {{ background: var(--miss-bg); border: 1px solid var(--miss-border); color: var(--miss-text); }}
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
    font-family: 'Newsreader', Georgia, serif; color: #f8fafc;
    margin-top: 1.6em; margin-bottom: 0.5em; line-height: 1.3;
  }}
  .article-card h1:first-child, .article-card h2:first-child {{ margin-top: 0; }}
  .article-card h2 {{ font-size: 22px; padding-bottom: 8px; border-bottom: 1px solid rgba(148, 163, 184, 0.16); color: #7dd3fc; }}
  .article-card h3 {{ font-size: 18px; color: #fcd34d; }}
  .article-card p {{ margin: 0.75em 0; color: #cbd5e1; }}
  .article-card strong {{ color: #f8fafc; }}
  .article-card ul, .article-card ol {{ padding-left: 20px; color: #cbd5e1; }}
  .article-card li {{ margin-bottom: 8px; }}
  .article-card table {{ width: 100%; border-collapse: collapse; margin: 18px 0; font-size: 14px; display: block; overflow-x: auto; }}
  .article-card th, .article-card td {{ padding: 10px 12px; border: 1px solid rgba(148, 163, 184, 0.18); text-align: left; }}
  .article-card th {{ background: rgba(30, 41, 59, 0.8); color: #f8fafc; font-weight: 600; }}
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
          <div class="avatar">{HOST_NAME[0]}</div>
          <div>
            <div class="host-name">Hosted by {HOST_NAME}</div>
            <div class="host-sub">Daily Audio Synthesis • {len(dated_list)} Sources</div>
          </div>
        </div>
        <div class="eq" id="eq"><span></span><span></span><span></span><span></span></div>
      </div>
      <audio id="pod" controls src="{audio_filename}"></audio>
      <div class="badges">{ok_badges}{ms_badges}</div>
    </section>
    <main class="article-card">{body_html}</main>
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
        now = datetime.now(IST).strftime("%d %b %Y • %I:%M %p IST")
        await notify_telegram(
            f"ℹ️ Morning Briefing Skipped ({now})\n"
            "No matching newspaper PDFs were found in the last 30 hours. Previous briefing remains live."
        )
        return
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
            time.sleep(10)

    # Dedicated cross-verification stage
    verified_extracts = cross_verify_extracts("\n---\n".join(parts))
    time.sleep(8)

    briefing, script = build_all(verified_extracts, dated_list, missing)

    os.makedirs("./docs", exist_ok=True)
    date_slug = now_ist.strftime("%Y-%m-%d")  # e.g., 2026-12-19
    audio_filename = f"{date_slug}_Executive_Briefing.mp3"
    mp3_path = f"./docs/{audio_filename}"
    # Slower, clearer broadcast pace (+4% instead of +15%)
    await edge_tts.Communicate(script, voice="en-US-AvaNeural", rate="+4%").save(mp3_path)

    now = now_ist.strftime("%d %b %Y • %I:%M %p IST")
    html = render_html(now, dated_list, missing, briefing, audio_filename)
    with open("./docs/index.html", "w") as f:
        f.write(html)
    with open("./docs/last_success.txt", "w") as f:
        f.write(now_ist.strftime("%Y-%m-%d"))

    summary_msg = (
        f"✅ Morning Briefing with {HOST_NAME} Ready ({now})\n"
        f"📰 Editions ({len(found)}/8 core): {', '.join(found.keys())}\n"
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
