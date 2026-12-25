import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common
import glossary

ELF_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_strings.json")
ELF_OUT_PATH = os.path.join(common.TRANS_DIR, "elf_translations.json")

# Official-style clean overrides for exact Japanese strings (memory card, punctuation, UI, ranks, etc.)
EXACT_OVERRIDES = {
    "「": '"',
    "」": '"',
    "『": '"',
    "』": '"',
    " 『": ' "',
    "』\n": '"\n',
    "：\n": ":\n",
    "・": "-",
    "・・・。": "...",
    "　": " ",
    "＞": ">",
    "＜": "<",
    "─": "-",
    "／": "/",
    "│": "|",
    "＼": "\\",
    "－－－－－－－－－－－－－－－－－－－－－－": "----------------------",
    "％": "%",
    "%d％": "%d%",
    "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
    "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
    "Ａ": "A", "Ｂ": "B", "Ｃ": "C", "Ｄ": "D", "Ｅ": "E",
    "Ｆ": "F", "Ｇ": "G", "Ｈ": "H", "Ｓ": "S",
    "第": "Wk ",
    "週目": "",
    "/%d週": "/%d wk",
    "大会": "Cup",
    "シングルス": "Singles",
    "ダブルス": "Doubles",
    "チーム戦": "Team Match",
    "スロット１": "Slot 1",
    "スロット２": "Slot 2",
    "未使用": "Empty",
    "は": " ",
    "が": " ",
    "の": " ",
    "コート": "Court",
    "ゲーム": "Games",
    "ロードされたデータは壊れています。": "Loaded data is corrupted.",
    "フォーマットが終了しました。": "Format complete.",
    "このままゲームを続けますか？": "Continue the game?",
    "このままゲームを開始しますか？": "Start the game?",
    "このままセーブを続けますか？": "Continue saving?",
    "このままロードを続けますか？": "Continue loading?",
    "このままデータ消去を続けますか？": "Continue deleting data?",
    "データロードが終了しました。": "Load complete.",
    "データセーブが終了しました。": "Save complete.",
    "セーブしてよろしいですか？\n": "Save the game?\n",
    "試合を中止します\nよろしいですか？": "Quit the match?",
    "チーム戦を中止します\nよろしいですか？": "Quit the team match?",
    "ライバルを勧誘することはできません。": "Cannot recruit rivals.",
    "チームの友情度が大きく上がった。": "Team bond rose greatly.",
    "チームの友情度が上がった。": "Team bond rose.",
    "チームの友情度が少し上がった。": "Team bond rose slightly.",
    "チームの友情度が少し下がった。": "Team bond dropped slightly.",
    "チームの友情度が大きく下がった。": "Team bond dropped greatly.",
    "大きく上がった。": "Rose greatly.",
    "上がった。": "Rose.",
    "少し上がった。": "Rose slightly.",
    "少し下がった。": "Dropped slightly.",
    "大きく下がった。": "Dropped greatly.",
    "『ボウリング』がおまけに追加されました。": '"Bowling" added to Bonus!',
    "『エキシビジョン』がおまけに追加されました。": '"Exhibition" added to Bonus!',
    "『ギャラリー』がおまけに追加されました。": '"Gallery" added to Bonus!',
    "宍戸（長髪）がおまけのエキシビジョンで\n選択できるようになりました。\n宍戸選択時にL2ボタンを押しながら選択してください。": (
        "Long-hair Shishido is now playable in Bonus Exhibition!\n"
        "Hold L2 when selecting Shishido."
    ),
    "使用するチームを選択してください。": "Select the team to use.",
    "遊びたいおまけを選択してください。": "Select a Bonus mode to play.",
    "見たいグラフィックのキャラクターを選択してください。": "Select a character to view artwork.",
    "方向キーの左右でグラフィックが切り替えられます。": "Use Left/Right on D-pad to switch art.",
    "Ａブロックのパスワードを入力してください。": "Enter Block A password.",
    "現在のオーダーのパスワードを表示しています。": "Showing password for current order.",
    "対戦方式を選択してください。": "Select match format.",
    "ポジションを決定してください。": "Select position.",
    "１Ｐのキャラクターを決定してください。": "Select 1P character.",
    "コートを選択してください。": "Select court.",
    "勝利ゲーム数を選択してください。": "Select games to win.",
    "シングルスかダブルスかを選択してください。": "Select Singles or Doubles.",
    "参加人数を選択してください。": "Select number of players.",
    "投球順を決定してください。": "Select bowling order.",
    "１番目に投げるキャラクターを決定してください。": "Select 1st bowler.",
    "秘密特訓": "Secret Drill",
    "参加後チームから追い出しました": "Joined, then kicked from team",
    "ストリートコート・昼": "Street Court (Day)",
    "ストリートコート・夜": "Street Court (Night)",
    "クラブハウスコート・昼": "Clubhouse (Day)",
    "クラブハウスコート・夜": "Clubhouse (Night)",
    "室内コート・昼": "Indoor (Day)",
    "室内コート・夜": "Indoor (Night)",
    "河川敷コート・昼": "Riverbank (Day)",
    "河川敷コート・夜": "Riverbank (Night)",
    "関東大会試合コート": "Kanto Tourney Court",
    "青学テニス部コート": "Seigaku Club Court",
    "氷帝テニス部コート": "Hyotei Club Court",
    "エキシビション ルール選択": "Exhibition - Rules",
    "エキシビション ポジション選択": "Exhibition - Position",
    "エキシビション チームオーダー編成": "Exhibition - Team Order",
    "氷帝１チーム": "Hyotei 1",
    "氷帝２チーム": "Hyotei 2",
    "不動峰チーム": "Fudomine",
    "聖ルドルフチーム": "St. Rudolph",
    "六角チーム": "Rokkaku",
    "山吹チーム": "Yamabuki",
    "めがねチーム": "Glasses Team",
    "Jr選抜チーム": "Jr. Select",
    "Ｗ兄弟チーム": "W Brothers",
    "阿久津チーム": "Akutsu Team",
    "渡邉テスト１": "Watanabe T1",
    "渡邉テスト２": "Watanabe T2",
}


def translate_memory_card_msg(s: str) -> str:
    """Cleanly translate official PS2 Memory Card system strings."""
    if "オートセーブを使用しています" in s and "\u3000\u3000\u3000\u3000" in s:
        # Preserve icon placeholder width: 6 fullwidth spaces = 120px -> 15 ASCII spaces (15 * 8 = 120px)
        return (
            "This game uses Autosave.\n"
            "               Do not remove the\n"
            "Memory Card (8MB) (for PS2)\n"
            "while this icon is shown."
        )
    if "セーブデータを作成しています" in s:
        return (
            "Creating save data on Memory Card (8MB)\n"
            "(for PS2) in slot %s.\n"
            "Do not remove the Memory Card."
        )
    if "フォーマットしています" in s:
        return (
            "Formatting Memory Card (8MB)\n"
            "(for PS2) in slot %s.\n"
            "Do not remove until complete."
        )
    if "フォーマットすることができませんでした" in s:
        return "Failed to format Memory Card (8MB)\n(for PS2) in slot %s."
    if "データをセーブすることができませんでした" in s:
        return "Failed to save data to Memory Card (8MB)\n(for PS2) in slot %s."
    if "破損している可能性があります" in s:
        return "Memory Card (8MB) (for PS2)\nin slot %s may be corrupted."
    if "セーブデータがありません" in s:
        return "No save data found on Memory Card (8MB)\n(for PS2) in slot %s."
    if "フォーマットされていません" in s:
        if "フォーマットしますか" in s:
            return "Memory Card (8MB) (for PS2)\nin slot %s is unformatted.\nFormat it now?"
        return "Memory Card (8MB) (for PS2)\nin slot %s is unformatted."
    if "差し込まれていません" in s:
        if "４８０キロバイト" in s:
            return (
                "No Memory Card (8MB) (for PS2)\n"
                "in slot %s. At least 480KB free\n"
                "space is required to save.\n"
                "Continue Team Mode?"
            )
    if "差し替えられました" in s:
        tail = "Continue the game?"
        if "セーブを続けますか" in s:
            tail = "Continue saving?"
        elif "ロードを続けますか" in s:
            tail = "Continue loading?"
        elif "データ消去を続けますか" in s:
            tail = "Continue deleting data?"
        return f"Memory Card (8MB) (for PS2)\nin slot %s was changed.\n{tail}"
    if "空き容量が足りません" in s or "４８０キロバイト" in s:
        return (
            "Not enough free space on Memory Card\n"
            "(8MB) (for PS2) in slot %s.\n"
            "480KB required. Continue Team Mode?"
        )
    # Fallback via MT if another MC variant appears
    return None


def mt_call(text: str, retries: int = 5) -> str:
    q = urllib.parse.quote(text)
    url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=ja&tl=en&dt=t&q={q}"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return "".join(seg[0] for seg in data[0] if seg[0])
        except Exception as e:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (2 ** attempt))
    return ""


def translate_batch(items: list) -> list:
    """Translate list of Japanese strings preserving format specifiers."""
    if not items:
        return []
    # Protect format tags and newlines
    fmt_re = re.compile(r"%[-+0-9.*]*[sdxXufc%]|\$H|\$h")
    protected = []
    maps = []
    for s in items:
        m = {}
        def repl(match):
            key = f"ZXQ{len(m)}Q"
            m[key] = match.group(0)
            return key
        ps = fmt_re.sub(repl, s)
        ps = ps.replace("\u3000", " ").replace("\n", " <BR> ")
        protected.append(ps)
        maps.append(m)

    delim_lines = [f"[[{i}]] {p}" for i, p in enumerate(protected)]
    joined = "\n".join(delim_lines)
    translated = mt_call(joined)

    # Parse back by [[i]]
    out = [None] * len(items)
    pattern = re.compile(r"\[\[(\d+)\]\]\s*")
    parts = pattern.split(translated)
    # parts: ['', '0', text0, '1', text1, ...]
    parsed_ok = True
    if len(parts) >= 3:
        for i in range(1, len(parts), 2):
            try:
                idx = int(parts[i])
                val = parts[i + 1].strip()
                if 0 <= idx < len(items):
                    out[idx] = val
            except Exception:
                parsed_ok = False
    if not parsed_ok or any(v is None for v in out):
        # Fallback: translate individually
        out = []
        for p in protected:
            out.append(mt_call(p).strip())
            time.sleep(0.1)

    # Restore placeholders and newlines
    final = []
    for val, m in zip(out, maps):
        val = val.replace("<BR>", "\n").replace("<br>", "\n").replace(" \n ", "\n").replace("\n ", "\n").replace(" \n", "\n")
        for key, orig_tag in m.items():
            # handle case/space distortion by MT
            val = re.sub(re.escape(key), orig_tag, val, flags=re.IGNORECASE)
        val = glossary.apply_en_fixes(val)
        final.append(val)
    return final


def try_glossary_char(s: str):
    """Exact character name match including optional 『...』 wrapper."""
    wrapped = s.startswith("『") and s.endswith("』")
    inner = s[1:-1] if wrapped else s
    inner_norm = inner.replace("\u3000", " ").strip()
    for cand in (inner, inner_norm, inner_norm.replace(" ", "")):
        if cand in glossary.CHARACTERS:
            en = glossary.CHARACTERS[cand]
            return f'"{en}"' if wrapped else en
    return None


def main():
    with open(ELF_STRS_PATH, encoding="utf-8") as f:
        elf_strs = json.load(f)
    elf_bin = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
    tables = common.load_glyph_tables(elf_bin)

    # Load existing translations if resuming
    existing = {}
    if os.path.exists(ELF_OUT_PATH):
        with open(ELF_OUT_PATH, encoding="utf-8") as f:
            existing = json.load(f)

    results = dict(existing)
    to_mt = []

    for x in elf_strs:
        eid = x["id"]
        s = x["orig_jp"]
        if eid in results and results[eid].get("en"):
            continue
        # 1. Exact override
        if s in EXACT_OVERRIDES:
            en = EXACT_OVERRIDES[s]
        # 2. Memory Card PS2 messages
        elif "ＰｌａｙＳｔａｔｉｏｎ" in s or ("メモリーカード" in s and "差込口" in s):
            mc = translate_memory_card_msg(s)
            if mc is not None:
                en = mc
            else:
                to_mt.append(x)
                continue
        # 3. Character name glossary (exact or 『...』)
        elif (gc := try_glossary_char(s)) is not None:
            en = gc
        # 4. School / exact glossary terms
        elif s in glossary.EXACT_GLOSSARY:
            en = glossary.EXACT_GLOSSARY[s]
        elif s.startswith("『") and s.endswith("』") and s[1:-1] in glossary.EXACT_GLOSSARY:
            en = f'"{glossary.EXACT_GLOSSARY[s[1:-1]]}"'
        else:
            to_mt.append(x)
            continue

        en = common.sanitize_text(en, tables)
        enc_len = len(common.encode_elf_bytes(en, tables))
        results[eid] = {
            "orig_jp": s,
            "en": en,
            "orig_bytes_len": x["orig_bytes_len"],
            "safe_slot_bytes": x["safe_slot_bytes"],
            "en_bytes_len": enc_len,
            "fits_in_place": enc_len <= x["safe_slot_bytes"],
            "has_refs": bool(x["data_ptrs"] or x["code_refs"]),
        }

    print(f"[ELF-TR] Direct/glossary matched: {len(results)} / {len(elf_strs)}, queuing {len(to_mt)} for MT...")

    # Batch translate remaining in chunks of 25
    batch_size = 25
    batches = [to_mt[i:i + batch_size] for i in range(0, len(to_mt), batch_size)]

    def run_batch(b):
        origs = [x["orig_jp"] for x in b]
        return b, translate_batch(origs)

    with ThreadPoolExecutor(max_workers=4) as ex:
        for bi, (b, ens) in enumerate(ex.map(run_batch, batches)):
            for x, en in zip(b, ens):
                # Re-wrap if original had 『...』
                s = x["orig_jp"]
                # Preserve exact trailing newline if original had one
                if s.endswith("\n") and not en.endswith("\n"):
                    en += "\n"
                elif not s.endswith("\n") and en.endswith("\n"):
                    en = en.rstrip("\n")
                # Preserve leading space if original started with ASCII space
                if s.startswith(" ") and not en.startswith(" "):
                    en = " " + en
                en = common.sanitize_text(en, tables)
                enc_len = len(common.encode_elf_bytes(en, tables))
                results[x["id"]] = {
                    "orig_jp": s,
                    "en": en,
                    "orig_bytes_len": x["orig_bytes_len"],
                    "safe_slot_bytes": x["safe_slot_bytes"],
                    "en_bytes_len": enc_len,
                    "fits_in_place": enc_len <= x["safe_slot_bytes"],
                    "has_refs": bool(x["data_ptrs"] or x["code_refs"]),
                }
            if (bi + 1) % 5 == 0 or bi == len(batches) - 1:
                print(f"  Batch {bi + 1}/{len(batches)} done ({len(results)}/{len(elf_strs)})")
                with open(ELF_OUT_PATH, "w", encoding="utf-8") as f:
                    json.dump(results, f, ensure_ascii=False, indent=2)

    # Summary check: format tags, overflows, slack reclaimed!
    fmt_mismatches = []
    overflows_with_ref = []
    overflows_noref = []
    reclaimed_slack = 0
    needed_slack = 0
    fmt_re = re.compile(r"%[-+0-9.*]*[sdxXufc%]")

    for x in elf_strs:
        r = results[x["id"]]
        orig_fmt = fmt_re.findall(x["orig_jp"])
        en_fmt = fmt_re.findall(r["en"])
        # Note: %d％ -> %d% produces '%' in en_fmt
        if orig_fmt != en_fmt and not (x["orig_jp"] == "%d％" and en_fmt == ["%d"]):
            fmt_mismatches.append((x["id"], x["orig_jp"], r["en"], orig_fmt, en_fmt))
        if r["en_bytes_len"] > r["safe_slot_bytes"]:
            need = (r["en_bytes_len"] + 1 + 7) & ~7  # 8-byte aligned
            needed_slack += need
            if r["has_refs"]:
                overflows_with_ref.append((x["id"], x["safe_slot_bytes"], r["en_bytes_len"], x["orig_jp"], r["en"]))
            else:
                overflows_noref.append((x["id"], x["safe_slot_bytes"], r["en_bytes_len"], x["orig_jp"], r["en"]))
        else:
            # Slack available after 8-byte-aligned end of en string inside safe_slot_bytes+1
            used_aligned = (r["en_bytes_len"] + 1 + 7) & ~7
            avail = (x["safe_slot_bytes"] + 1) - used_aligned
            if avail >= 8:
                reclaimed_slack += avail

    print(f"\n[ELF-TR] Summary for {len(results)} strings:")
    print(f"  Format tag mismatches: {len(fmt_mismatches)}")
    for m in fmt_mismatches[:15]:
        print("   FMT:", m)
    print(f"  Fits in-place: {len(results) - len(overflows_with_ref) - len(overflows_noref)} / {len(results)}")
    print(f"  Overflows WITH refs (relocatable): {len(overflows_with_ref)} (need ~{needed_slack} bytes; reclaimed slack ~{reclaimed_slack} bytes)")
    print(f"  Overflows NO refs (MUST shorten!): {len(overflows_noref)}")
    for o in overflows_noref:
        print("   NOREF-OVERFLOW:", o)


if __name__ == "__main__":
    main()
