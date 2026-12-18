"""Naya Nivesh cloud updater: asks Google Gemini (with Google Search) for the latest
IPO GMP list and for analyses of current IPOs, and writes data/ai.json.
The app downloads that file, so every user gets AI data without their own key.
Runs on GitHub Actions; the API key comes from a repository secret."""
import datetime as dt, json, os, re, sys, time, urllib.request, urllib.error

KEY = os.environ.get("GEMINI_API_KEY", "").strip()
BASE = "https://generativelanguage.googleapis.com/v1beta/"
OUT = "data/ai.json"
MAX_ANALYSES = int(os.environ.get("MAX_ANALYSES", "3"))
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
today = dt.datetime.now(IST).date().isoformat()


def req(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers={"x-goog-api-key": KEY, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=180) as f:
            return json.load(f)
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")
        try:
            j = json.loads(msg)["error"]
            det = [d.get("violations") or d.get("retryDelay") for d in j.get("details", []) if d.get("violations") or d.get("retryDelay")]
            msg = j.get("message", "")[:160] + " " + json.dumps(det)[:400]
        except Exception:
            msg = msg[:400]
        raise RuntimeError(f"HTTP {e.code}: {msg}")


def ver(n):
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
    return float(m.group(1)) if m else 0


def pick_model():
    ms = [m["name"].split("/", 1)[1] for m in req("models?pageSize=200").get("models", [])
          if "generateContent" in m.get("supportedGenerationMethods", [])]
    ms = [n for n in ms if n.startswith("gemini-") and not re.search(r"(tts|image|audio|live|embed|vision|robotics|computer|thinking-exp|learnlm|nano|cyber)", n)]
    rank = lambda n: ver(n) * 10 + (3 if "flash" in n else 0) - (2 if "lite" in n else 0) - (5 if re.search("preview|exp", n) else 0) - (1 if "latest" in n else 0) - (1 if "pro" in n else 0)
    ms.sort(key=rank, reverse=True)
    return ms


def ask(model, prompt):
    j = req(f"models/{model}:generateContent", {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "tools": [{"google_search": {}}]})
    c = (j.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []))
    src = [{"t": g["web"].get("title", ""), "u": g["web"]["uri"]} for g in (c.get("groundingMetadata") or {}).get("groundingChunks", []) if g.get("web")]
    return text, src[:8]


def json_from(t):
    t = re.sub(r"```(?:json)?", "", t or "")
    starts = [k for k in (t.find("{"), t.find("[")) if k >= 0]
    if not starts:
        return None
    a = min(starts)
    b = t.rfind("}" if t[a] == "{" else "]")
    for s in (t[a:b + 1], re.sub(r",\s*([}\]])", r"\1", t[a:b + 1])):
        try:
            return json.loads(s)
        except Exception:
            pass
    return None


def cname(s):
    s = re.sub(r"\s+", " ", str(s or ""))
    s = re.sub(r"\b(IPO|SME|NSE|BSE|Emerge|Mainboard|Ltd\.?|Limited|Upcoming|Open|Closed|Listed)\b", "", s, flags=re.I)
    s = re.sub(r"[()\[\]]", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -–·")


def slg(s):
    return re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9]+", "-", cname(s).lower().replace("&", "")))


GMP_PROMPT = ("Today is {d} (India). Use Google Search (IPO GMP trackers such as investorgain, ipocentral, ipowatch, chittorgarh, gmpipowatch, and NSE/BSE) "
              "to list EVERY Indian mainboard and SME IPO that is currently open for bidding, opens in the next 10 days, or has closed but not yet listed. "
              "Give the latest grey market premium (GMP) reported today or yesterday.\nReturn ONLY a JSON array, no other text. Each item: "
              '{{"name":"company name","segment":"Mainboard" or "SME","status":"Open"|"Upcoming"|"Closed","price_band":[low,high],"lot":0,"issue_size_cr":0,'
              '"open":"YYYY-MM-DD","close":"YYYY-MM-DD","listing":"YYYY-MM-DD","gmp":number or null,"gmp_date":"YYYY-MM-DD","subscription_total":number or null,"registrar":""}}. '
              "Use null when unknown; never guess numbers. Exclude InvITs, REITs, rights issues and debt issues.")

AI_PROMPT = ('Today is {d} (India). You are an equity research assistant writing a neutral, educational analysis of the Indian IPO "{n}" ({seg}). Use Google Search: the company\'s RHP/DRHP on SEBI/NSE/BSE, '
             "the price-band announcement, exchange subscription data, reputable financial news, and IPO GMP trackers. Facts already known: {facts}\n\n"
             "Return ONLY one JSON object, no other text, with this shape (use null when unknown; never invent numbers; amounts in ₹ crore):\n"
             '{{"about":"2-3 sentences on what the company does","sector":"","promoters":"","objects":["use of IPO proceeds"],"financials":[{{"fy":"FY25","revenue_cr":0,"pat_cr":0,"ebitda_margin_pct":0,"ronw_pct":0,"debt_cr":0}}],'
             '"valuation":{{"pe_post_issue":0,"peer_median_pe":0,"mcap_cr":0,"comment":"one sentence"}},"peers":[{{"name":"","pe":0,"ronw":0}}],"strengths":["3-5 points"],"risks":["3-5 points incl. RHP risk factors"],'
             '"price_band":[0,0],"lot":0,"issue_size_cr":0,"dates":{{"open":"YYYY-MM-DD","close":"YYYY-MM-DD","allot":"YYYY-MM-DD","list":"YYYY-MM-DD"}},"registrar":"",'
             '"gmp":{{"value":0,"as_of":"YYYY-MM-DD"}},"subscription":{{"total":0,"qib":0,"nii":0,"retail":0,"as_of":"YYYY-MM-DD"}},"anchor":"one line or null",'
             '"listing_outlook":"2 sentences on likely listing based on GMP and demand","long_term_outlook":"2 sentences on business quality and valuation","scores":{{"listing":0,"long_term":0}},"summary":"3-4 sentence neutral summary"}}\n'
             "Scores are 0-100 (higher = stronger). Do NOT tell the reader to apply, buy, sell or avoid; describe facts, positives and risks only.")


def main():
    if not KEY:
        print("No Gemini API key secret found (GEMINI_API_KEY). Nothing to do.")
        return 0
    try:
        old = json.load(open(OUT))
    except Exception:
        old = {"ai": {}}
    out = {"v": 1, "ts": int(time.time() * 1000), "date": today, "gmp": old.get("gmp", []), "gmp_ts": old.get("gmp_ts", 0), "gmp_src": old.get("gmp_src", []), "ai": old.get("ai", {}), "model": old.get("model", "")}
    models = pick_model()
    if not models:
        print("No usable Gemini model for this key")
        return 1
    model = models[0]
    out["model"] = model
    print("Model:", model)

    dead = set()
    print("Models available:", ", ".join(models[:8]))

    def ask_any(prompt):
        last = None
        order = models[:2] + [x for x in models if 'lite' in x] + models[2:]
        for m in list(dict.fromkeys(order))[:10]:
            if m in dead:
                continue
            try:
                return ask(m, prompt) + (m,)
            except RuntimeError as e:
                last = e
                print("  ", m, "failed:", e)
                dead.add(m)
        raise last or RuntimeError("all models out of quota")

    try:
        text, src, m = ask_any(GMP_PROMPT.format(d=today))
        arr = json_from(text)
        if isinstance(arr, list) and arr:
            out["gmp"] = [x for x in arr if isinstance(x, dict) and x.get("name")]
            out["gmp_ts"] = int(time.time() * 1000)
            out["gmp_src"] = src
            print("GMP rows:", len(out["gmp"]))
        else:
            print("GMP answer unreadable")
    except Exception as e:
        print("GMP failed:", e)
        # diagnose: does the key work at all without Google Search?
        for m in [x for x in models if "lite" in x][:1] + models[:2]:
            try:
                j = req(f"models/{m}:generateContent", {"contents": [{"role": "user", "parts": [{"text": "Reply with OK"}]}]})
                print("Diagnostic without search,", m, ": works")
            except RuntimeError as e2:
                print("Diagnostic without search,", m, ":", str(e2)[:300])

    live = {slg(x["name"]): x for x in out["gmp"]}
    # keep analyses only for IPOs still current or recently seen (30 days)
    cutoff = int(time.time() * 1000) - 30 * 864e5
    out["ai"] = {k: v for k, v in out["ai"].items() if k in live or v.get("ts", 0) > cutoff}
    todo = sorted(live.items(), key=lambda kv: out["ai"].get(kv[0], {}).get("ts", 0))
    done = 0
    for k, x in todo:
        if done >= MAX_ANALYSES:
            break
        prev = out["ai"].get(k)
        if prev and time.time() * 1000 - prev.get("ts", 0) < 3 * 864e5:
            continue
        facts = json.dumps({kk: x.get(kk) for kk in ("segment", "status", "price_band", "lot", "issue_size_cr", "open", "close", "listing", "gmp", "subscription_total", "registrar")})
        try:
            text, src, m = ask_any(AI_PROMPT.format(d=today, n=cname(x["name"]), seg=x.get("segment") or "", facts=facts))
            a = json_from(text)
            if isinstance(a, dict):
                out["ai"][k] = {"name": cname(x["name"]), "ts": int(time.time() * 1000), "a": a, "src": src, "model": m}
                done += 1
                print("Analysed:", x["name"])
        except Exception as e:
            print("Analysis failed for", x["name"], e)
            if len(dead) >= min(10, len(models)):
                break
        time.sleep(4)
    os.makedirs("data", exist_ok=True)
    json.dump(out, open(OUT, "w"), ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
