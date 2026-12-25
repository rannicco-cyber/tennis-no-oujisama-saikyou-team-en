"""Antigravity `run_workflow` script for resumable LLM retranslation of ELF/KSTS strings.

NOTE: This file is NOT runnable as plain Python. It depends on the Antigravity
`run_workflow` agent harness, which injects `agent`, `log`, `phase`, and
`WORKSPACES` and consumes the top-level `yield` directives. It is kept in the
repository only to document how the committed translations in `translation/`
were produced; building and verifying the ISO do not run this script.
"""
import json
import os
import re
from pathlib import Path

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
FMT_RE = re.compile(r"%[-+0-9.*]*[sdxXufc%]")
ELF_CTRL_RE = re.compile(r"\$[Hh]|\$C:[0-9A-Fa-f]{4}")

ROOT = Path(WORKSPACES[0])
TRANS_DIR = ROOT / "translation"
WORK_DIR = ROOT / "build" / "llm_retrans"
ELF_SHARD_DIR = WORK_DIR / "elf_shards"
KSTS_SHARD_DIR = WORK_DIR / "ksts_shards"
ELF_SHARD_DIR.mkdir(parents=True, exist_ok=True)
KSTS_SHARD_DIR.mkdir(parents=True, exist_ok=True)

# Preserved verbatim: intentional particle spaces/suffix & hand-aligned Autosave layout
ELF_SKIP_IDS = {"ELF_0511", "ELF_0512", "ELF_0520", "ELF_1109", "ELF_0420"}

SCHEMA = {
    "type": "object",
    "properties": {
        "translations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "en": {"type": "string"},
                },
                "required": ["id", "en"],
            },
        }
    },
    "required": ["translations"],
}

GLOSSARY_GUIDE = """CANONICAL NAMES & TERMS (always use these exact spellings):
Schools: 青学/青春学園=Seigaku, 青春学園中等部=Seishun Academy, 氷帝=Hyotei, 立海=Rikkai, 不動峰=Fudomine, 聖ルドルフ=St. Rudolph, 山吹=Yamabuki, 六角=Rokkaku, 城成湘南=Josei Shonan, 緑山=Midoriyama, 銀華=Ginka, 柿ノ木=Kakinoki, 玉林=Gyokurin.
Seigaku: 越前リョーマ=Ryoma Echizen, 越前南次郎=Nanjiro Echizen, 手塚国光=Kunimitsu Tezuka, 大石秀一郎=Shuichiro Oishi, 不二周助=Shusuke Fuji, 菊丸英二=Eiji Kikumaru, 乾貞治=Sadaharu Inui, 河村隆=Takashi Kawamura (タカさん=Taka-san), 桃城武=Takeshi Momoshiro (モモ=Momo), 海堂薫=Kaoru Kaido, 竜崎桜乃=Sakuno Ryuzaki, 竜崎スミレ=Sumire Ryuzaki (Coach Ryuzaki), 堀尾聡史=Satoshi Horio, カツオ=Katsuo, カチロー=Kachiro, 小坂田朋香=Tomoka Osakada, カルピン=Karupin.
Hyotei: 跡部景吾=Keigo Atobe, 忍足侑士=Yuushi Oshitari, 宍戸亮=Ryo Shishido, 鳳長太郎=Chotaro Ohtori, 向日岳人=Gakuto Mukahi, 芥川慈郎=Jirou Akutagawa, 樺地崇弘=Munehiro Kabaji, 日吉若=Wakashi Hiyoshi, 滝萩之介=Haginosuke Taki, 榊太郎=Taro Sakaki (Coach Sakaki).
Rikkai: 幸村精市=Seiichi Yukimura, 真田弦一郎=Genichiro Sanada, 柳蓮二=Renji Yanagi, 仁王雅治=Masaharu Niou, 柳生比呂士=Hiroshi Yagyu, 丸井ブン太=Bunta Marui, ジャッカル桑原=Jackal Kuwahara, 切原赤也=Akaya Kirihara.
Fudomine: 橘桔平=Kippei Tachibana, 橘杏=An Tachibana, 神尾アキラ=Akira Kamio, 伊武深司=Shinji Ibu, 石田鉄=Tetsu Ishida, 桜井雅也=Masaya Sakurai, 内村京介=Kyosuke Uchimura, 森辰徳=Tatsunori Mori.
St. Rudolph: 観月はじめ=Hajime Mizuki, 赤澤吉朗=Yoshirou Akazawa, 木更津淳=Atsushi Kisarazu, 柳沢慎也=Shinya Yanagisawa, 野村拓也=Takuya Nomura, 金田一郎=Ichirou Kaneda, 不二裕太=Yuta Fuji.
Yamabuki: 千石清純=Kiyosumi Sengoku, 亜久津仁=Jin Akutsu, 南健太郎=Kentaro Minami, 東方雅美=Masami Higashikata, 壇太一=Taichi Dan, 室町十次=Toji Muromachi, 伴田幹也=Mikiya Banda.
Rokkaku: 葵剣太郎=Kentaro Aoi, 佐伯虎次郎=Kojiro Saeki, 黒羽春風=Harukaze Kurobane, 天根ヒカル=Hikaru Amane, 樹希彦=Marehiko Itsuki, 木更津亮=Ryo Kisarazu, オジイ=Oji.
Others: 梶本貴久=Takahisa Kajimoto, 若人弘=Hiroshi Wakato, 神城玲治=Reiji Shinjo, 井上守=Mamoru Inoue, 芝砂織=Saori Shiba.
Terms: 全国大会=Nationals, 関東大会=Kanto Tournament, 都大会=Tokyo Tournament, 地区予選=District Preliminaries, 練習試合=Practice Match, レギュラー=Regular, 非レギュラー=Non-Regular, シングルス=Singles, ダブルス=Doubles, チーム戦=Team Match, オーダー=Order, エキシビション=Exhibition, 部長=Captain, 副部長=Vice-Captain, 監督=Coach, 友情度=bond / teamwork, 気力=Spirit, 体力=Stamina, 技=move / skill, ツイストサーブ=Twist Serve, ドライブB=Drive B, ドライブA=Drive A, 零式ドロップ=Zero-Shiki Drop, 羆落とし=Higuma Otoshi, つばめ返し=Tsubame Gaeshi, 白鯨=Hakugei, ブーメランスネイク=Boomerang Snake, ダンクスマッシュ=Dunk Smash, ジャックナイフ=Jack Knife, 波動球=Hadokyu, ムーンボレー=Moon Volley, スカッドサーブ=Scud Serve, 破滅への輪舞曲=Rondo Towards Destruction, 無我の境地=Muga no Kyochi, 風林火山=Furinkazan, 手塚ゾーン=Tezuka Zone, 菊丸ビーム=Kikumaru Beam, 菊丸バズーカ=Kikumaru Bazooka, 菊丸ステップ=Kikumaru Step, レーザービーム=Laser Beam, 乾汁=Inui Juice.

STYLE & VOICE RULES:
- Write natural, lively, idiomatic English for a Prince of Tennis PS2 RPG — NOT literal translationese or machine-translation phrasing.
- Do NOT leave romanized Japanese tics or MT errors like "Teme", "da-ne", "yada", "dame", "Ore-sama", or raw kana/kanji.
- Never write robotic phrases like "Thank you for your hard work" for お疲れ様 — use natural phrasing ("Good work today", "Nice job out there", "Thanks for sticking with it", "Great practice", etc.).
- Avoid stiff repetitive stock phrases ("Is that so?", "It can't be helped", "That's quite a place"). Vary phrasing to match the character's attitude (blunt/tough, polite/formal, upbeat/playful, calm/analytical, cocky/regal, Kansai warmth, shy/nervous).
- Output clean ASCII punctuation where appropriate (straight ' and ", ... instead of …, no emoji, no Japanese characters).
- Never output raw <G:XXXX> tags; translate around them naturally.
- Use natural English sentence flow rather than echoing Japanese syntax."""


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def normalize_en(s: str) -> str:
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = (
        s.replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2026", "...")
        .replace("\u3000", " ")
        .replace("\u3001", ", ")
        .replace("\u3002", ".")
        .replace("\uff01", "!")
        .replace("\uff1f", "?")
        .replace("\uff08", "(")
        .replace("\uff09", ")")
        .replace("\uff5e", "~")
        .replace("\u2212", "-")
        .replace("\u2013", "-")
        .replace("\u2014", "-")
    )
    return s


def sjis_len(s: str) -> int:
    # Approximate ELF byte length (ASCII=1, most non-ASCII=2)
    b = 0
    i = 0
    while i < len(s):
        if s[i : i + 2] in ("$H", "$h"):
            b += 2
            i += 2
        elif s[i : i + 3] == "$C:" and i + 7 <= len(s):
            b += 4
            i += 7
        else:
            b += 1 if ord(s[i]) < 0x80 else 2
            i += 1
    return b


def check_elf_item(item: dict, en: str) -> bool:
    if not isinstance(en, str):
        return False
    en_c = normalize_en(en)
    if item["orig_jp"].strip() and not en_c.strip():
        return False
    if JP_RE.search(en_c):
        return False
    orig_fmt = FMT_RE.findall(item["orig_jp"])
    en_fmt = FMT_RE.findall(en_c)
    if orig_fmt != en_fmt and not (item["orig_jp"] == "%d％" and en_fmt == ["%d", "%%"]):
        return False
    orig_ctrl = ELF_CTRL_RE.findall(item["orig_jp"])
    en_ctrl = ELF_CTRL_RE.findall(en_c)
    if orig_ctrl != en_ctrl:
        return False
    if not item["has_refs"] and sjis_len(en_c) > item["max_bytes"]:
        return False
    return True


def check_ksts_item(item: dict, en: str) -> bool:
    if not isinstance(en, str):
        return False
    en_c = normalize_en(en).replace("\n", " ")
    en_c = re.sub(r"  +", " ", en_c).strip()
    if item["orig_jp"].strip() and not en_c:
        return False
    if JP_RE.search(en_c):
        return False
    if "<G:" in en_c or "$C:" in en_c:
        return False
    return True


def load_valid_shard(path: Path, items: list, validator) -> dict:
    if not path.exists():
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        valid = {}
        for it in items:
            iid = it["id"]
            if iid in data and validator(it, data[iid]):
                valid[iid] = data[iid]
        return valid
    except Exception:
        return {}


async def translate_elf_shard(idx: int, items: list) -> tuple:
    shard_path = ELF_SHARD_DIR / f"shard_{idx:03d}.json"
    done = load_valid_shard(shard_path, items, check_elf_item)
    pending = [it for it in items if it["id"] not in done]
    if not pending:
        return idx, True, len(done), 0

    for attempt in range(1, 4):
        if not pending:
            break
        payload = []
        for it in pending:
            row = {"id": it["id"], "jp": it["orig_jp"]}
            if not it["has_refs"]:
                row["max_bytes"] = it["max_bytes"]
            if it["orig_jp"].endswith("\n"):
                row["keep_trailing_newline"] = True
            payload.append(row)

        prompt = (
            f"ELF UI/Database Localization Shard {idx:03d} ({len(pending)} items).\n"
            "Do NOT call any file, search, or shell tools. Translate every entry directly and return immediately via `finish`.\n\n"
            f"{GLOSSARY_GUIDE}\n\n"
            "ELF-SPECIFIC RULES:\n"
            "- Keep UI labels, team names, titles, and messages crisp and concise (English replaces short Japanese slots!).\n"
            "- Preserve ALL printf format tags (%s, %d, etc.) in the exact same order/count. For '%d％', output '%d%%'.\n"
            "- Preserve ALL $H, $h, $C:XXXX tokens exactly if present.\n"
            "- For any item with `max_bytes`, keep the output strictly <= max_bytes ASCII characters.\n"
            "- For any item with `keep_trailing_newline: true`, preserve the trailing '\\n'.\n"
            "- Return EVERY single requested id exactly once.\n\n"
            f"ITEMS:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            res = await agent(
                prompt,
                schema=SCHEMA,
                role=f"Localize ELF #{idx:03d} (try {attempt})",
                model="flash",
            )
            by_id = {x["id"]: normalize_en(x["en"]) for x in res.get("translations", []) if isinstance(x, dict) and "id" in x and "en" in x}
            for it in pending:
                iid = it["id"]
                if iid in by_id and check_elf_item(it, by_id[iid]):
                    done[iid] = by_id[iid]
            atomic_write_json(shard_path, done)
            pending = [it for it in items if it["id"] not in done]
        except Exception as e:
            log(f"[ELF #{idx:03d}] attempt {attempt} error: {e}")

    return idx, len(pending) == 0, len(done), len(pending)


QUOTA_HIT = False


def is_quota_error(err: Exception) -> bool:
    s = str(err)
    return ("RESOURCE_EXHAUSTED" in s) or ("Individual quota reached" in s) or ("HTTP 429" in s) or ("code 429" in s)


async def translate_ksts_shard(idx: int, items: list) -> tuple:
    global QUOTA_HIT
    batch_name = f"batch_{items[0]['id']}.json"
    shard_path = KSTS_SHARD_DIR / batch_name
    done = load_valid_shard(shard_path, items, check_ksts_item)
    pending = [it for it in items if it["id"] not in done]
    if not pending:
        return batch_name, True, len(done), 0

    for attempt in range(1, 4):
        if not pending or QUOTA_HIT:
            break
        # Flatten line-break wraps inside orig_jp so agents see complete natural sentences
        payload = []
        for it in pending:
            jp_flat = it["orig_jp"].replace("\n", "")
            payload.append({"id": it["id"], "jp": jp_flat})

        prompt = (
            f"KSTS Dialogue Localization {batch_name} ({len(pending)} lines).\n"
            "Do NOT call any file, search, or shell tools. Translate every single line directly into natural, character-appropriate English and return immediately via `finish`.\n\n"
            f"{GLOSSARY_GUIDE}\n\n"
            "DIALOGUE RULES:\n"
            "- Output single-paragraph English text with NO embedded newlines (an automated VWF wrapper will line-wrap each box).\n"
            "- Keep lines concise and punchy so they fit comfortably in a 4-line PS2 dialogue box (roughly <= 165 chars whenever the Japanese allows).\n"
            "- Translate '<G:FFFF>' if encountered naturally (e.g. pause/interjection like 'Oh, ' — never output literal '<G:FFFF>').\n"
            "- Return EVERY single requested id exactly once.\n\n"
            f"ITEMS:\n{json.dumps(payload, ensure_ascii=False)}"
        )
        try:
            res = await agent(
                prompt,
                schema=SCHEMA,
                role=f"Localize {batch_name} (try {attempt})",
                model="flash",
            )
            by_id = {}
            for x in res.get("translations", []):
                if isinstance(x, dict) and "id" in x and "en" in x:
                    val = re.sub(r"  +", " ", normalize_en(x["en"]).replace("\n", " ")).strip()
                    by_id[x["id"]] = val
            for it in pending:
                iid = it["id"]
                if iid in by_id and check_ksts_item(it, by_id[iid]):
                    done[iid] = by_id[iid]
            atomic_write_json(shard_path, done)
            pending = [it for it in items if it["id"] not in done]
        except Exception as e:
            log(f"[KSTS {batch_name}] attempt {attempt} error: {e}")
            if is_quota_error(e):
                QUOTA_HIT = True
                break

    return batch_name, len(pending) == 0, len(done), len(pending)


# ---------------------------------------------------------------------------
# Phase 1: ELF SJIS (1,214 strings; skip 5 preserved + pure non-JP entries)
# ---------------------------------------------------------------------------
phase("Phase 1: ELF SJIS")
with open(TRANS_DIR / "elf_strings.json", "r", encoding="utf-8") as f:
    elf_strs = json.load(f)

elf_todo = []
for x in elf_strs:
    eid = x["id"]
    if eid in ELF_SKIP_IDS:
        continue
    if not JP_RE.search(x["orig_jp"]):
        continue
    elf_todo.append({
        "id": eid,
        "orig_jp": x["orig_jp"],
        "has_refs": bool(x.get("data_ptrs") or x.get("code_refs")),
        "max_bytes": x.get("safe_slot_bytes", 128),
    })

ELF_BATCH = 175
elf_shards = [elf_todo[i : i + ELF_BATCH] for i in range(0, len(elf_todo), ELF_BATCH)]
log(f"ELF SJIS: {len(elf_todo)} JP entries across {len(elf_shards)} shards")

elf_results = await parallel(
    list(enumerate(elf_shards)),
    lambda pair: translate_elf_shard(pair[0], pair[1]),
)
elf_failed = [r for r in elf_results if not r[1]]
log(f"ELF SJIS done: {len(elf_results) - len(elf_failed)}/{len(elf_results)} shards complete, failed={len(elf_failed)}")
if elf_failed:
    log(f"ELF failed shards: {elf_failed}")

# ---------------------------------------------------------------------------
# Phase 2: KSTS Dialogue (resume across all saved shards, 250/batch, waves of 8)
# ---------------------------------------------------------------------------
phase("Phase 2: KSTS Dialogue")
with open(TRANS_DIR / "ksts_unique.json", "r", encoding="utf-8") as f:
    ksts_uniq = json.load(f)

item_by_id = {x["id"]: x for x in ksts_uniq}
already_done = {}
for p in sorted(KSTS_SHARD_DIR.glob("*.json")):
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if k in item_by_id and check_ksts_item(item_by_id[k], v):
                    already_done[k] = v
    except Exception:
        pass

pending_all = [x for x in ksts_uniq if x["id"] not in already_done]
KSTS_BATCH = 250
ksts_shards = [pending_all[i : i + KSTS_BATCH] for i in range(0, len(pending_all), KSTS_BATCH)]
WAVE_SIZE = 8
log(f"KSTS: {len(already_done)}/{len(ksts_uniq)} already cached; {len(pending_all)} remaining across {len(ksts_shards)} batches (waves of {WAVE_SIZE})")

ksts_failed = []
total_waves = (len(ksts_shards) + WAVE_SIZE - 1) // WAVE_SIZE if ksts_shards else 0
for wstart in range(0, len(ksts_shards), WAVE_SIZE):
    if QUOTA_HIT:
        log("Stopping remaining waves because quota limit was hit.")
        break
    wend = min(len(ksts_shards), wstart + WAVE_SIZE)
    wave_pairs = [(i, ksts_shards[i]) for i in range(wstart, wend)]
    wave_res = await parallel(
        wave_pairs,
        lambda pair: translate_ksts_shard(pair[0], pair[1]),
    )
    bad = [r for r in wave_res if not r[1]]
    ksts_failed.extend(bad)
    log(
        f"KSTS wave {wstart // WAVE_SIZE + 1}/{total_waves} ({wstart}..{wend - 1}): "
        f"ok={len(wave_res) - len(bad)}/{len(wave_res)}"
        + (f" bad={bad}" if bad else "")
    )

# Recount total unique completed valid KSTS IDs on disk
final_done = set()
for p in sorted(KSTS_SHARD_DIR.glob("*.json")):
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                if k in item_by_id and check_ksts_item(item_by_id[k], v):
                    final_done.add(k)
    except Exception:
        pass

print(json.dumps({
    "elf_shards": len(elf_shards),
    "elf_failed": elf_failed,
    "ksts_total": len(ksts_uniq),
    "ksts_done": len(final_done),
    "ksts_remaining": len(ksts_uniq) - len(final_done),
    "ksts_batches_run": len(ksts_shards),
    "ksts_failed": ksts_failed,
    "quota_hit": QUOTA_HIT,
}, indent=2))
