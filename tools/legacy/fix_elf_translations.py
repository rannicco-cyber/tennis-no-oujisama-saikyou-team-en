import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common

ELF_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_strings.json")
ELF_OUT_PATH = os.path.join(common.TRANS_DIR, "elf_translations.json")

# Fix exact Japanese string -> polished English
BY_JP = {
    # Character name fixes (MT literal translations / order / kanji variants)
    "森": "Mori",
    "『森辰徳』": '"Tatsunori Mori"',
    "滝": "Taki",
    "源": "Minamoto",
    "季楽": "Kira",
    "昆川": "Kongawa",
    "昆川\u3000純平": "Junpei Kongawa",
    "昆川純平": "Junpei Kongawa",
    "『昆川純平』": '"Junpei Kongawa"',
    "許斐": "Konomi",
    "許斐\u3000剛": "Takeshi Konomi",
    "許斐剛": "Takeshi Konomi",
    "『許斐剛』": '"Takeshi Konomi"',
    "羽生\u3000一斗": "Kazuto Habu",
    "羽生一斗": "Kazuto Habu",
    "『羽生一斗』": '"Kazuto Habu"',
    "柳": "Yanagi",
    "首藤": "Shudo",
    "首藤聡": "Satoshi Shudo",
    "『首藤聡』": '"Satoshi Shudo"',
    "小坂田": "Osakada",
    "小坂田朋香": "Tomoka Osakada",
    "『小坂田朋香』": '"Tomoka Osakada"',
    "南": "Minami",
    "新渡米": "Nitobe",
    "新渡米稲吉": "Ineyoshi Nitobe",
    "『新渡米稲吉』": '"Ineyoshi Nitobe"',
    "赤澤\u3000熙朗": "Yoshirou Akazawa",
    "赤澤熙朗": "Yoshirou Akazawa",
    "『赤澤熙朗』": '"Yoshirou Akazawa"',
    "芝砂織": "Saori Shiba",
    "『芝砂織』": '"Saori Shiba"',
    "水野カツオ": "Katsuo Mizuno",
    "『水野カツオ』": '"Katsuo Mizuno"',
    "『錦織翼』": '"Tsubasa Nishikori"',
    "『橘桔平』": '"Kippei Tachibana"',
    "『伊武深司』": '"Shinji Ibu"',
    "『神尾アキラ』": '"Akira Kamio"',
    "『石田鉄』": '"Tetsu Ishida"',
    "『桜井雅也』": '"Masaya Sakurai"',
    "『内村京介』": '"Kyosuke Uchimura"',
    "『泉智也』": '"Tomoya Izumi"',
    "『福士ミチル』": '"Michiru Fukushi"',
    "『九鬼貴一』": '"Kiichi Kuki"',
    "『季楽靖幸』": '"Yasuyuki Kira"',
    "『源拓馬』": '"Takuma Minamoto"',
    "『北村航』": '"Wataru Kitamura"',
    "『高瀬聖人』": '"Masato Takase"',
    "『津多茜』": '"Akane Tsuta"',
    "『季楽泰造』": '"Taizo Kira"',
    "『井上守』": '"Mamoru Inoue"',
    "『加藤勝郎』": '"Katsuro Kato"',
    "『荒井将史』": '"Masashi Arai"',
    "『池田雅也』": '"Masaya Ikeda"',
    "『林大介』": '"Daisuke Hayashi"',
    "『喜多一馬』": '"Ichiuma Kita"',
    "『壇太一』": '"Taichi Dan"',

    # MT batch bleed fixes & adjacent fragments
    "は練習中の技をマスターした！": " mastered the move!",
    "と固くダブルスを組む約束を交わした。": " agreed to play Doubles!",
    "『全てのチーム員』": '"All Members"',
    "への友情度が": " bond ",
    "%dヒット%dスマッシュ": "%d Hit %d Smash",
    "のことが苦手なようだ…。": " seems uneasy with it...",
    "と一緒の練習をしたくないようだ…。": " dislikes training together...",
    "とダブルスが組みたいようだ。": " wants to play Doubles.",
    "の意思が十分に浸透した。": "'s will came through.",
    "を家まで送っていった。": " walked them home.",
    "(前衛)": "(Front)",
    "(後衛)": "(Back)",
    "奥の": "Far ",
    "手前の": "Near ",
    "コートの": "court ",
    "のキャラクターを決定してください。": "Select a player.",
    "投目、": " roll, ",
    "さんの投球です。": " is bowling.",
    "このチームはやりやすい": "This team works great.",
    "を入れたらどう？": " should join?",
    "とダブルスが組みたい": "Want Doubles w/ them",
    "大会が楽しみ": "Excited for the Cup",
    "もっと鍛えて欲しい": "Train harder please",
    "リーダーも練習頑張って欲しい": "Leader, train hard too",
    "この調子で十分": "Doing fine as is",
    "みんなでメンタルを鍛えていきたい": "Let's train our Mental!",
    "みんなでスタミナを鍛えていきたい": "Let's train our Stamina!",
    "筋トレがしたい": "Want Strength drills",

    # Training / tennis terminology fixes
    "走り込み": "Endurance Run",
    "筋トレ": "Strength",
    "ダッシュ": "Dash",
    "サーブ練習": "Serve Drill",
    "スマッシュ練習": "Smash Drill",
    "ラリー練習": "Rally Drill",
    "サーブ": "Serve",
    "ラリー": "Rally",
    "ロブ": "Lob",
    "技修得": "Learn Move",
    "坊主愛好会": "Buzzcut Club",
    "胃薬常備組": "Antacid Squad",
    "寝る子は天才": "Sleepy Geniuses",
    "病院患者の集い": "Hospital Crew",
    "立ちはだかる壁": "Towering Wall",
    "鍛錬特訓修行精進": "Pure Training",
    "頭に何かつけてる": "Headwear Gang",
    "は『": ' "',
    "』を取得した。": '" gained.',
    "』を抱えた。": '" suffered.',
    "』を失った。": '" lost.',
    "』を克服した。": '" overcome.',
    "』を習得した。": '" learned.',
    "』を修得した。": '" learned.',
    "・\u3000ギャラリー\n": "- Gallery\n",
    "・\u3000オプション\n": "- Options\n",
    "・\u3000隠し要素\n": "- Secrets\n",
    "%d／%d週目": "Wk %d/%d",
    "%d％": "%d%%",
    "読みと瞬発力を鍛える練習": "Reflex & agility drill",
    "チーム員の信頼度、リーダー技が確認できます。": "Check team bond and leader moves.",
    "以前参加の申し込みを断りました": "Previously declined invite.",
    "整体でリフレッシュを図った。": "Refreshed with a massage.",
    "%sが整体にはまり、練習を休んだ。": "%s got hooked on massage and skipped.",
    "整体を習っている%sにマッサージを頼んだ。": "Asked %s for a sports massage.",
    "整体を習っている%sに練習に身を入れてもらうよう頼んだ。": "Told %s to focus on training.",
    "橘（金髪）がおまけのエキシビジョンで\n選択できるようになりました。\n橘選択時にL2ボタンを押しながら選択してください。": (
        "Blonde Tachibana unlocked in Exhibition!\n"
        "Hold L2 when selecting Tachibana."
    ),
    "『テニスの王子様\u3000最強チームを結成せよ！』は\nオートセーブを使用しています。\n\u3000\u3000\u3000\u3000\u3000\u3000が表示されている間は\n”ＰｌａｙＳｔａｔｉｏｎ$H\u3000$h２”\n専用メモリーカード（８ＭＢ）を\n抜かないようにしてください。": (
        "This game uses Autosave.\n"
        "               Do not remove the\n"
        "Memory Card (8MB) (for PS2)\n"
        "while this icon is shown."
    ),
    "ＭＥＭＯＲＹ$H\u3000$hＣＡＲＤ差込口%sに\n”ＰｌａｙＳｔａｔｉｏｎ$H\u3000$h２”\n専用メモリーカード（８ＭＢ）が\n差し込まれていません。": (
        "No Memory Card (8MB) (for PS2)\n"
        "inserted in slot %s."
    ),
    "ＭＥＭＯＲＹ$H\u3000$hＣＡＲＤ差込口%sの\n”ＰｌａｙＳｔａｔｉｏｎ$H\u3000$h２”\n専用メモリーカード（８ＭＢ）には\n『テニスの王子様$H\u3000$h最強チームを結成せよ！』のデータがありません。": (
        "No save data found on Memory Card\n"
        "(8MB) (for PS2) in slot %s."
    ),
    "はけがのため、今週の練習はできなくなった。": " is injured and cannot train this week.",
    "と２週にまたがる特別練習を行う約束をした。": " agreed to a 2-week special drill.",
    "の今週の練習効果が上がった！": "'s training boost rose this week!",
    "の今週の練習効果が下がった…。": "'s training boost fell this week...",
    "次週の休日コマンドは練習試合だけになりました。": "Next day off: Practice Match only.",
    "がチームに参加した。": " joined the team.",
    "にチームから外れてもらった。": " was removed from the team.",
    "がチームから抜けた。": " left the team.",
    "がライバルチームに参加した。": " joined a rival team.",
    "が勧誘できるようになりました。": " can now be recruited.",
    "はチームに手応えを感じている。": " feels confident in the team.",
    "はチームのまとまりを感じている。": " feels team unity.",
    "チームに": "Team: ",
    "番目に投げるキャラクターを決定してください。": "Select bowler for this turn.",
    "出場選手が重複しています。\nオーダーを訂正してください。": "Duplicate players!\nPlease fix your order.",
    "その選手を勧誘することはできません。": "Cannot recruit that player.",
    "チームから外した選手を勧誘することはできません。": "Cannot re-recruit removed players.",
    "データロードが終了しました。": "Load complete.",
    "データセーブが終了しました。": "Save complete.",
    "みなで遊んだ帰り道、夜景がきれいだった。": "Saw a great night view on the way home.",
    "%sと%sに好きな相手とダブルスを組めなかったことを愚痴られた。": "%s & %s vented about Doubles pairings.",
    "%sと%sの関係が修復された。": "%s and %s patched things up.",
    "%sらに基礎練習を大事さを訴えた。": "Reminded %s's group to mind basics.",
    "偶然見かけた%sと夜の特訓をした。": "Did surprise night drills with %s.",
    "以前からもめていた%sと%sが仲直りした。": "%s and %s finally made up.",
    "公園の噂の正体は%sだった。": "The park rumor was actually %s.",
    "大会関係者からすてきな差し入れがあった。": "Got a nice gift from tournament staff.",
    "%sにダブルスを組みたい相手がいると訴えられた。": "%s asked for a Doubles partner.",
    "%sの練習風景が%sの参考になったようだ。": "%s's drills inspired %s.",
    "街中で%sと出会い突然の勝負。辛くも勝利。": "Met %s in town; barely won a duel.",
    "街で遊ぶ%sらとリズムゲーム勝負をした。": "Played a rhythm game with %s's group.",
    "町中で%sと出会い突然の勝負。負けてしまった…。": "Met %s in town; lost a sudden duel...",
    "街中で%sと再び出会い勝負。辛くも勝利。": "Rematched %s in town; barely won.",
}


def main():
    with open(ELF_STRS_PATH, encoding="utf-8") as f:
        elf_s = json.load(f)
    with open(ELF_OUT_PATH, encoding="utf-8") as f:
        elf_t = json.load(f)

    elf_bin = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
    tables = common.load_glyph_tables(elf_bin)

    fixed = 0
    for x in elf_s:
        eid = x["id"]
        s = x["orig_jp"]
        if s in BY_JP:
            en = common.sanitize_text(BY_JP[s], tables)
            enc_len = len(common.encode_elf_bytes(en, tables))
            elf_t[eid] = {
                "orig_jp": s,
                "en": en,
                "orig_bytes_len": x["orig_bytes_len"],
                "safe_slot_bytes": x["safe_slot_bytes"],
                "en_bytes_len": enc_len,
                "fits_in_place": enc_len <= x["safe_slot_bytes"],
                "has_refs": bool(x["data_ptrs"] or x["code_refs"]),
            }
            fixed += 1

    # Also check any remaining mismatched newlines or quote typos across ALL entries
    nl_issues = []
    jp_re = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
    jp_left = []
    over_tight = 0
    slack_total = 0
    over_noref = []
    for x in elf_s:
        r = elf_t[x["id"]]
        if "\n" in r["en"] and "\n" not in x["orig_jp"]:
            nl_issues.append((x["id"], x["orig_jp"], r["en"]))
        if jp_re.search(r["en"]):
            jp_left.append((x["id"], x["orig_jp"], r["en"]))
        slot_cap = x["safe_slot_bytes"] + 1
        if r["en_bytes_len"] > x["safe_slot_bytes"]:
            over_tight += r["en_bytes_len"] + 1
            slack_total += slot_cap  # old slot freed when relocated
            if not r["has_refs"]:
                over_noref.append((x["id"], x["orig_jp"], r["en"]))
        else:
            avail = slot_cap - (r["en_bytes_len"] + 1)
            if avail > 0:
                slack_total += avail

    with open(ELF_OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(elf_t, f, ensure_ascii=False, indent=2)

    print(f"[ELF-FIX] Applied {fixed} polished overrides.")
    print(f"  Remaining unexpected newlines: {len(nl_issues)}")
    print(f"  Remaining JP chars: {len(jp_left)}")
    print(f"  Overflows w/o refs: {len(over_noref)}")
    print(f"  Tight relocated bytes needed: {over_tight}, total freed slack: {slack_total}, NET SURPLUS: +{slack_total - over_tight} bytes!")


if __name__ == "__main__":
    main()
