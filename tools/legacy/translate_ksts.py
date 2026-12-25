import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common
import glossary

KSTS_UNIQUE_PATH = os.path.join(common.TRANS_DIR, "ksts_unique.json")
KSTS_OUT_PATH = os.path.join(common.TRANS_DIR, "ksts_translations.json")
KSTS_LONG_PATH = os.path.join(common.TRANS_DIR, "ksts_long_lines.json")

TOKEN_RE = re.compile(r"<G:[0-9A-Fa-f]{4}>|\$H|\$h|\$\$")
JP_CHAR_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
DELIM_SPLIT_RE = re.compile(r"\[\[\s*(\d+)\s*\]\]\s*")
SENT_NL_RE = re.compile(r"([。！？…♪★☆」』）!?])\n")

SHORT_EXACT = {
    "はい": "Yes",
    "いいえ": "No",
    "はい。": "Yes.",
    "いいえ。": "No.",
    "うん": "Yeah",
    "うん。": "Yeah.",
    "ううん": "Nope",
    "ああ": "Yeah",
    "ああ。": "Yeah.",
    "おう": "Yeah",
    "おう。": "Yeah.",
    "えっ？": "Huh?",
    "え？": "Huh?",
    "ん？": "Hmm?",
    "は？": "Huh?",
    "なに？": "What?",
    "何？": "What?",
    "誰？": "Who?",
    "了解！": "Got it!",
    "了解。": "Got it.",
    "わかった": "Got it.",
    "わかった。": "Got it.",
    "分かった。": "Got it.",
    "ありがとう": "Thanks.",
    "ありがとう！": "Thanks!",
    "ありがとうございます。": "Thank you very much.",
    "ありがとうございます！": "Thank you very much!",
    "ごめん": "Sorry.",
    "ごめん！": "Sorry!",
    "ごめんなさい。": "I'm sorry.",
    "すまん": "Sorry.",
    "すまない": "Sorry.",
    "よし！": "Alright!",
    "よし": "Alright.",
    "ふう…": "Phew...",
    "はあ…": "Sigh...",
    "くっ…": "Ghk...",
    "っ！": "!",
    "……": "...",
    "…": "...",
    "・・・": "...",
    "…。": "...",
    "！": "!",
    "？": "?",
    "！？": "!?",
    "？！": "?!",
    "まだまだだね": "You still have lots more to work on.",
    "まだまだだね。": "You still have lots more to work on.",
    "まだまだだな": "You still have lots more to work on.",
    "まだまだだな。": "You still have lots more to work on.",
    "おつかれ": "Good work.",
    "お疲れ様": "Good work.",
    "お疲れ様。": "Good work.",
    "お疲れ様！": "Good work!",
    "お疲れ様でした。": "Good work today.",
    "お疲れ様でした！": "Good work today!",
    "よろしく": "Nice working with you.",
    "よろしく！": "Nice working with you!",
    "よろしく。": "Nice working with you.",
    "よろしくお願いします。": "Pleased to work with you.",
    "よろしくお願いします！": "Pleased to work with you!",
    "勝った！": "We won!",
    "負けた…": "We lost...",
    "やるな": "Not bad.",
    "やるな！": "Not bad!",
    "やるね": "Not bad.",
    "やるね！": "Not bad!",
    "行くぞ！": "Let's go!",
    "いくぞ！": "Let's go!",
    "行こう！": "Let's go!",
    "いこう！": "Let's go!",
    "ドンマイ！": "Don't mind it!",
    "ナイス！": "Nice!",
    "ファイト！": "Fight!",
    "おう！": "Yeah!",
    "おうっ！": "Yeah!",
    "はい！": "Yes!",
    "はいっ！": "Yes!",
    "いいぞ！": "Good!",
    "すごい！": "Amazing!",
    "すげえ！": "Awesome!",
    "ふふっ": "Heh.",
    "ふふっ…": "Heh...",
    "ははっ": "Haha.",
    "ははは！": "Hahaha!",
    "あはは！": "Ahaha!",
    "えへへ": "Ehehe.",
    "っ…": "...",
    "ちっ": "Tch.",
    "ちっ…": "Tch...",
    "おい！": "Hey!",
    "おい": "Hey.",
    "なあ": "Hey.",
    "ねえ": "Hey.",
    "ちょっと": "Hey, wait.",
    "待て！": "Wait!",
    "待って！": "Wait!",
    "やめろ！": "Stop it!",
    "なんだと！？": "What did you say!?",
    "何だと！？": "What did you say!?",
    "そんな…": "No way...",
    "まさか…": "No way...",
    "なるほど": "I see.",
    "なるほど。": "I see.",
    "そうか": "I see.",
    "そうか。": "I see.",
    "そうだな": "Yeah, true.",
    "そうだな。": "Yeah, true.",
    "そうですね": "That's right.",
    "そうですね。": "That's right.",
    "その通りだ": "Exactly.",
    "その通りだ。": "Exactly.",
    "大丈夫か？": "Are you okay?",
    "大丈夫？": "Are you okay?",
    "大丈夫だ": "I'm fine.",
    "大丈夫だ。": "I'm fine.",
    "大丈夫": "I'm fine.",
    "大丈夫。": "I'm fine.",
    "頑張れ！": "Do your best!",
    "がんばれ！": "Do your best!",
    "頑張ろう！": "Let's do our best!",
    "頑張るぞ！": "Let's give it our all!",
    "サンキュー": "Thanks.",
    "サンキュー！": "Thanks!",
    "サンキュ！": "Thanks!",
    "オッケー！": "Okay!",
    "ＯＫ！": "OK!",
    "ＯＫ": "OK",
    "バーニング！": "Burning!",
    "カモーン！": "Come on!",
    "アーン？": "Aahn?",
    "アーン！": "Aahn!",
    "ウス": "Ossu.",
    "ウス。": "Ossu.",
    "ウス！": "Ossu!",
    "プピーナ": "Ppiina.",
    "ピヨー": "Piyo.",
    "プリッ": "Puri.",
    "プリ": "Puri.",
    "ばっちし！": "Perfect!",
    "ばっちグー！": "Awesome!",
    "だーね": "Da-ne.",
    "だーね。": "Da-ne.",
    "ッス": "ssu.",
    "ホイホイ": "Hoi hoi.",
    "にゃー": "Nya.",
    "ぐぬぬ…": "Gnn...",
    "ムカつく…": "So annoying...",
    "油断せずにいこう": "Let's not let our guard down.",
    "油断せずにいこう。": "Let's not let our guard down.",
    "油断せずにいこう！": "Let's not let our guard down!",
}

_rate_lock = threading.Lock()
_last_req_time = 0.0


def mt_post(text: str, retries: int = 6) -> str:
    global _last_req_time
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=ja&tl=en&dt=t"
    body = urllib.parse.urlencode({"q": text}).encode("utf-8")
    for attempt in range(retries):
        try:
            # Gentle global pacing to avoid aggressive 429s
            with _rate_lock:
                now = time.monotonic()
                wait = max(0.0, 0.08 - (now - _last_req_time))
                if wait:
                    time.sleep(wait)
                _last_req_time = time.monotonic()

            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
                },
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return "".join(seg[0] for seg in data[0] if seg[0])
        except Exception as e:
            if attempt == retries - 1:
                raise RuntimeError(f"MT failed after {retries} attempts: {e}")
            sleep_s = min(30.0, 1.5 * (2 ** attempt))
            time.sleep(sleep_s)
    return ""


def preprocess_jp(s: str):
    """Join soft mid-sentence wraps and protect control tokens."""
    tok_map = {}

    def repl_tok(m):
        k = f"ZXQ{len(tok_map)}Q"
        tok_map[k] = m.group(0)
        return k

    t = TOKEN_RE.sub(repl_tok, s)
    # Join sentence-ending newlines with space, mid-sentence wraps with empty string
    t = SENT_NL_RE.sub(r"\1 ", t)
    t = t.replace("\n", "")
    t = t.replace("\u3000", " ").strip()
    return t, tok_map


def postprocess_en(en: str, tok_map: dict, tables: dict) -> str:
    # Restore control tokens
    for k, orig in tok_map.items():
        en = re.sub(re.escape(k), lambda _: orig, en, flags=re.IGNORECASE)
    en = glossary.apply_en_fixes(en)
    en = common.sanitize_text(en, tables)
    # Wrap cleanly using exact VWF widths
    en = common.wrap_vwf(en, tables, max_px=380, space_w=common.EN_SPACE_WIDTH)
    return en


def translate_batch(batch_items: list, tables: dict) -> list:
    """Translate list of (uid, orig_jp). Returns list of (uid, wrapped_en)."""
    prepped = []
    maps = []
    for uid, orig_jp in batch_items:
        p, tm = preprocess_jp(orig_jp)
        if not p:
            prepped.append("")
            maps.append(tm)
            continue
        prepped.append(p)
        maps.append(tm)

    # Skip sending empty strings to MT
    send_indices = [i for i, p in enumerate(prepped) if p and JP_CHAR_RE.search(p)]
    raw_outs = list(prepped)

    if send_indices:
        joined = "\n".join(f"[[{i}]] {prepped[i]}" for i in send_indices)
        tr_text = mt_post(joined)
        parts = DELIM_SPLIT_RE.split(tr_text)
        parsed = {}
        if len(parts) >= 3:
            for k in range(1, len(parts) - 1, 2):
                try:
                    idx = int(parts[k])
                    val = parts[k + 1].strip()
                    parsed[idx] = val
                except Exception:
                    pass

        missing = [i for i in send_indices if i not in parsed or not parsed[i]]
        for i in send_indices:
            if i in parsed and parsed[i]:
                raw_outs[i] = parsed[i]

        # Retry any missing/misaligned lines individually (and any line with leftover JP)
        for i in send_indices:
            if i in missing or JP_CHAR_RE.search(raw_outs[i]):
                if prepped[i]:
                    try:
                        single = mt_post(prepped[i]).strip()
                        if single:
                            raw_outs[i] = single
                    except Exception:
                        pass

    results = []
    for (uid, orig_jp), out_s, tm in zip(batch_items, raw_outs, maps):
        # Remove accidental leftover delimiters like [[12]]
        out_s = re.sub(r"^\[\[\d+\]\]\s*", "", out_s).strip()
        final_en = postprocess_en(out_s, tm, tables)
        results.append((uid, final_en))
    return results


def make_batches(items: list, max_items: int = 28, max_chars: int = 1600) -> list:
    batches = []
    cur = []
    cur_chars = 0
    for item in items:
        s_len = len(item[1]) + 8
        if cur and (len(cur) >= max_items or cur_chars + s_len > max_chars):
            batches.append(cur)
            cur = []
            cur_chars = 0
        cur.append(item)
        cur_chars += s_len
    if cur:
        batches.append(cur)
    return batches


def save_atomic(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def main():
    elf_bin = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
    tables = common.load_glyph_tables(elf_bin)

    with open(KSTS_UNIQUE_PATH, encoding="utf-8") as f:
        uniques = json.load(f)

    translations = {}
    if os.path.exists(KSTS_OUT_PATH):
        with open(KSTS_OUT_PATH, encoding="utf-8") as f:
            translations = json.load(f)
        print(f"[KSTS-TR] Resuming from {len(translations)}/{len(uniques)} existing translations.")

    # Quick smoke test of POST endpoint
    test = mt_post("[[0]] 負けないよ！\n[[1]] いい勝負だな。")
    print(f"[KSTS-TR] POST endpoint smoke test: {test!r}")

    to_mt = []
    direct = 0
    for u in uniques:
        uid = u["id"]
        if uid in translations:
            continue
        s = u["orig_jp"]
        s_stripped = s.strip()
        # Check direct exact matches (short expressions, names, punctuation-only)
        if s_stripped in SHORT_EXACT:
            en = postprocess_en(SHORT_EXACT[s_stripped], {}, tables)
            translations[uid] = en
            direct += 1
        elif s_stripped in glossary.EXACT_GLOSSARY:
            en = postprocess_en(glossary.EXACT_GLOSSARY[s_stripped], {}, tables)
            translations[uid] = en
            direct += 1
        elif not JP_CHAR_RE.search(s):
            # Pure punctuation / symbols / ASCII / control glyphs
            p, tm = preprocess_jp(s)
            translations[uid] = postprocess_en(p, tm, tables)
            direct += 1
        else:
            to_mt.append((uid, s))

    print(f"[KSTS-TR] Direct/exact: {direct}, remaining for MT: {len(to_mt)} (total {len(uniques)})")
    if direct:
        save_atomic(KSTS_OUT_PATH, translations)

    batches = make_batches(to_mt, max_items=28, max_chars=1600)
    print(f"[KSTS-TR] Created {len(batches)} batches. Starting translation with 6 workers...")

    t0 = time.monotonic()
    done_batches = 0
    failed_batches = 0

    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(translate_batch, b, tables): bi for bi, b in enumerate(batches)}
        for fut in as_completed(futs):
            bi = futs[fut]
            try:
                res = fut.result()
                for uid, en in res:
                    translations[uid] = en
            except Exception as e:
                failed_batches += 1
                print(f"  [WARN] Batch {bi} failed: {e}", flush=True)
            done_batches += 1
            if done_batches % 25 == 0 or done_batches == len(batches):
                elapsed = time.monotonic() - t0
                rate = done_batches / elapsed if elapsed > 0 else 0
                eta = (len(batches) - done_batches) / rate if rate > 0 else 0
                print(
                    f"  Progress: {done_batches}/{len(batches)} batches | "
                    f"{len(translations)}/{len(uniques)} lines | "
                    f"{elapsed:.1f}s elapsed, ETA {eta:.0f}s | failed={failed_batches}",
                    flush=True,
                )
                save_atomic(KSTS_OUT_PATH, translations)

    # Final audit: missing, leftover JP (excluding explicit allowlist), and >4-line wraps
    allow_ksts = common.load_jp_allowlist()["ksts"]
    missing = [u["id"] for u in uniques if u["id"] not in translations]
    leftover_jp = []
    allowed_jp = []
    long_lines = []
    for u in uniques:
        uid = u["id"]
        if uid not in translations:
            continue
        en = translations[uid]
        if JP_CHAR_RE.search(en):
            if uid in allow_ksts:
                allowed_jp.append(uid)
            else:
                leftover_jp.append((uid, u["orig_jp"], en))
        nlines = en.count("\n") + 1
        if nlines > 4:
            long_lines.append({"id": uid, "lines": nlines, "orig_lines": u["orig_line_count"], "en": en, "orig_jp": u["orig_jp"]})

    with open(KSTS_LONG_PATH, "w", encoding="utf-8") as f:
        json.dump(long_lines, f, ensure_ascii=False, indent=2)

    print(f"\n[KSTS-TR] DONE! Translated: {len(translations)}/{len(uniques)}")
    print(f"  Missing: {len(missing)}")
    print(f"  Leftover JP chars: {len(leftover_jp)} (allowlisted: {len(allowed_jp)})")
    if leftover_jp:
        for row in leftover_jp[:10]:
            print("   LEFTOVER:", row)
    print(f"  Lines wrapping >4 lines: {len(long_lines)} (saved to {KSTS_LONG_PATH})")
    if missing or leftover_jp:
        sys.exit(1)


if __name__ == "__main__":
    main()
