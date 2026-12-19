"""The evaluation questions and their answer key.

The key is computed here with plain SQL and small loops, or copied from the department web page. It
never calls the BounMCP tools or their helper modules, so an error in a tool shows up as a wrong answer.

`uv run python eval/questions.py` writes questions.json and answer_key.csv (for checking by hand).
"""

from __future__ import annotations

import csv
import json
import sqlite3
from itertools import product
from pathlib import Path

TERM = "2026/2027-1"
HERE = Path(__file__).parent
db = sqlite3.connect(f"file:{HERE.parent / 'data/boun.sqlite'}?mode=ro", uri=True)


def q(sql: str, *args):
    return db.execute(sql, args).fetchall()


def one(sql: str, *args):
    return q(sql, *args)[0][0]


def section(ref: str, term: str = TERM) -> dict:
    code, sec = ref.split(".")
    sid, date, slot = q("SELECT id, exam_date, exam_slot FROM section WHERE term=? AND code=? AND section=?", term, code, sec)[0]
    lectures, groups = set(), {}
    for kind, idx, day, n in q("SELECT kind, idx, day, slot FROM meeting WHERE section_id=?", sid):
        if kind == "LEC":
            lectures.add((day, n))
        else:
            groups.setdefault(kind, {}).setdefault(idx, set()).add((day, n))
    return {"lec": lectures, "groups": groups, "exam": (date, slot) if date else None}


def attendances(ref: str):
    """Every way to attend a section: its lectures plus one group of each LAB / PS kind."""
    s = section(ref)
    for picked in product(*[g.values() for g in s["groups"].values()]):
        yield s["lec"].union(*picked)


def conflict_hours(*refs: str) -> int:
    best = 99
    for combo in product(*[list(attendances(r)) for r in refs]):
        cells = [c for cells in combo for c in cells]
        best = min(best, sum(1 for c in set(cells) if cells.count(c) > 1))
    return best


def refs_of(code: str) -> list[str]:
    return [f"{code}.{s}" for (s,) in q("SELECT section FROM section WHERE term=? AND code=? ORDER BY 1", TERM, code)]


def instructor(code: str, term: str = TERM) -> str:
    return one("SELECT instructor FROM section WHERE term=? AND code=? ORDER BY section", term, code)


def quota_rows(ref: str) -> list[dict]:
    code, sec = ref.split(".")
    return json.loads(one("SELECT rows_json FROM quota_snapshot WHERE term=? AND code=? AND section=? ORDER BY scraped_at DESC", TERM, code, sec))


def cmpe_may_register(ref: str) -> bool:
    code, sec = ref.split(".")
    rows = q("SELECT open_only_for, not_open_for FROM quota_snapshot WHERE term=? AND code=? AND section=? ORDER BY scraped_at DESC", TERM, code, sec)
    only, never = (json.loads(x) for x in rows[0]) if rows else ([], [])
    if (only and "COMPUTER ENGINEERING" not in only) or "COMPUTER ENGINEERING" in never:
        return False
    quotas = quota_rows(ref) if rows else []
    return not quotas or any(
        r["department"] in ("ALL", "COMPUTER ENGINEERING") and r["status"] in ("ALL", "UNDERGRADUATE") and r["quota"] != 0
        for r in quotas
    )


def hss_that_fit(*current: str) -> list[str]:
    exams = {section(r)["exam"] for r in current} - {None}
    out = []
    for code, sec in q("SELECT code, section FROM section WHERE term=? AND code IN (SELECT code FROM hss_course)", TERM):
        ref = f"{code}.{sec}"
        if section(ref)["exam"] not in exams and cmpe_may_register(ref) and conflict_hours(*current, ref) == conflict_hours(*current):
            out.append(ref)
    return out


def final_rooms(code: str) -> list[str]:
    return sorted({r for (r,) in q("SELECT room FROM exam WHERE term=? AND kind='final' AND code=? AND room!=''", TERM, code)})


def free_rooms(building: str, day: str, slots: tuple[int, ...]) -> list[str]:
    rooms = {r for (r,) in q("SELECT DISTINCT room FROM meeting m JOIN section s ON s.id=m.section_id WHERE term=? AND room LIKE ?", TERM, building + " %")}
    marks = ",".join("?" * len(slots))
    busy = {r for (r,) in q(f"SELECT DISTINCT room FROM meeting m JOIN section s ON s.id=m.section_id WHERE term=? AND day=? AND slot IN ({marks})", TERM, day, *slots)}
    return sorted(rooms - busy)


FIRST_YEAR = ["MATH101", "PHYS121", "CHEM105", "CMPE101", "EC101"]
JUNIOR = (
    "MATH101, MATH102, PHYS121, PHYS201, PHYS202, CHEM105, CMPE150, CMPE160, CMPE220, CMPE230, CMPE240, CMPE250, CMPE260, "
    "EC101, EC102, MATH201, MATH202, EE210, EE212, TK221, TK222, CMPE300, CMPE322, CMPE343, HTR311, HTR312, PSY101"
)
CODE = "virgülle ayrılmış ders kodları, örn. CMPE150, MATH101"
YN = "EVET veya HAYIR"
NUM = "tek sayı"
SEC = "section, örn. CMPE150.02"

# (category, question, answer format, kind, key). Kinds: name, set, number, yesno, text, any (one of), plan.
QUESTIONS = [
    # course information
    ("course", "Bu dönem CMPE250'yi hangi hoca veriyor?", "ad soyad", "name", instructor("CMPE250")),
    ("course", "Bilgisayar mühendisliği (CMPE) bölümünün bu dönemki 'yapay öğrenme' dersini kim veriyor?", "ad soyad", "name", instructor("CMPE462")),
    ("course", "How many ECTS is CMPE481 this term?", "one number", "number", one("SELECT ects FROM section WHERE term=? AND code='CMPE481'", TERM)),
    ("course", "How many sections of MATH201 are offered this term?", "one number", "number", len(refs_of("MATH201"))),
    ("course", "CMPE350 bu dönem açıldı mı?", YN, "yesno", bool(refs_of("CMPE350"))),
    ("course", "CMPE344'ün Salı günkü dersi hangi sınıfta?", "sınıf kodu, örn. BM A2", "text",
     one("SELECT DISTINCT room FROM meeting m JOIN section s ON s.id=m.section_id WHERE term=? AND code='CMPE344' AND day='T' AND kind='LEC'", TERM)),
    ("course", "CMPE322 derslerinin gün ve başlangıç saatleri neler?", "virgülle ayrılmış, her ders saati ayrı: örn. M 09:00, M 10:00, Th 13:00", "set",
     [f"{d} {8 + n:02d}:00" for d, n in section("CMPE322.01")["lec"]]),
    # conflicts
    ("conflict", "CMPE250.01 ile IE310.01 haftada kaç saat çakışıyor?", NUM, "number", conflict_hours("CMPE250.01", "IE310.01")),
    ("conflict", "How many hours per week do CMPE362.01 and IE310.01 overlap?", "one number", "number", conflict_hours("CMPE362.01", "IE310.01")),
    ("conflict", "CMPE443.01 ve CMPE481.01'i birlikte alacağım. Hiç çakışma olmaması için CMPE443'ün hangi LAB grubunu seçmeliyim?", NUM, "number",
     next(i for i, c in section("CMPE443.01")["groups"]["LAB"].items() if not c & section("CMPE481.01")["lec"])),
    ("conflict", "CMPE443.01 ile ED211.01'i birlikte alırsam, en uygun lab grubunu seçsem bile en az kaç saat çakışma olur?", NUM, "number", conflict_hours("CMPE443.01", "ED211.01")),
    ("conflict", "If I take CMPE443.01, CMPE344.01, CMPE362.01 and IE310.01 and choose the best lab groups, what is the minimum number of conflicting hours per week?", "one number", "number",
     conflict_hours("CMPE443.01", "CMPE344.01", "CMPE362.01", "IE310.01")),
    ("conflict", "CMPE220.02 alıyorum. Bununla çakışmayan MATH102 section'ları hangileri?", "virgülle ayrılmış section'lar, örn. MATH102.01", "set",
     [r for r in refs_of("MATH102") if conflict_hours("CMPE220.02", r) == 0]),
    ("conflict", "CMPE344.01 ve CMPE462.01 ders programında çakışıyor mu?", YN, "yesno", conflict_hours("CMPE344.01", "CMPE462.01") > 0),
    # prerequisites (as recorded in the registration system)
    ("prereq", "Sadece MATH101'i geçtim. Kayıt sistemine göre MATH202'yi alabilir miyim?", YN, "yesno", False),
    ("prereq", "I passed MATH101 and MATH201. Do I satisfy the course prerequisites of MATH202?", "YES or NO", "yesno", True),
    ("prereq", "Kayıt sistemine göre CMPE250'nin ön koşulunu hangi dersler (herhangi biri) sağlar?", CODE, "set", json.loads(one("SELECT groups_json FROM prerequisite WHERE code='CMPE250'"))[0]),
    ("prereq", "CMPE343'ü geçtim ama IE256, MATH343 ya da MATH344 almadım. Kayıt sistemindeki IE306 ön koşulunu sağlıyor muyum?", YN, "yesno", False),
    ("prereq", "I passed PSY111 but not PSY101. Do I meet the prerequisite of PSY241?", "YES or NO", "yesno", True),
    ("prereq", "CMPE462'yi almak için hocanın onayı (consent) gerekiyor mu?", YN, "yesno", True),
    # quotas
    ("quota", "CMPE322.01'de bilgisayar mühendisliği lisans öğrencileri için kontenjan kaç?", NUM, "number",
     next(r["quota"] for r in quota_rows("CMPE322.01") if r["department"] == "COMPUTER ENGINEERING" and r["status"] == "UNDERGRADUATE")),
    ("quota", "HIST105.01'de bilgisayar mühendisliği bölümüne kota ayrılmış mı?", YN, "yesno", cmpe_may_register("HIST105.01")),
    ("quota", "Which EC101 section gives a quota specifically to the Computer Engineering department?", "section, e.g. CMPE150.02", "set",
     [r for r in refs_of("EC101") if any(x["department"] == "COMPUTER ENGINEERING" for x in quota_rows(r))]),
    # curriculum: keys copied from cmpe.bogazici.edu.tr, read on 2026-12-17
    ("curriculum", "CMPE'nin 2025 müfredatında 4. dönemdeki seçmeli olmayan (kodu belli) dersler neler?", CODE, "set", ["MATH202", "EE212", "CMPE222", "CMPE244", "TK222"]),
    ("curriculum", "CMPE 2025 müfredatında toplam kaç HSS seçmelisi var?", NUM, "number", 2),
    ("curriculum", "In the pre-2025 CMPE curriculum, which two courses does CMPE354 replace?", "comma-separated course codes", "set", ["CMPE352", "CMPE451"]),
    ("curriculum", "Eski (2025 öncesi) CMPE müfredatındaki tamamlayıcı (CC) seçmelilerin en az kaçı CMPE kodlu olmalı?", NUM, "number", 3),
    ("curriculum", "EE310, CMPE öğrencileri için tamamlayıcı (complementary) seçmeli olarak sayılır mı?", YN, "yesno", False),
    ("curriculum", "Can BIO333 (Biochemistry Laboratory) count as a science elective in the CMPE 2025 curriculum?", "YES or NO", "yesno", False),
    ("curriculum", f"2025 öncesi CMPE müfredatındayım. Geçtiğim dersler: {JUNIOR}. Kodu belli zorunlu derslerden hangileri kaldı? (Müfredattaki asıl kodları yaz, yerlerine geçen yeni dersleri değil.)", CODE, "set",
     ["CMPE344", "IE310", "CMPE321", "CMPE350", "CMPE352", "CMPE362", "IE306", "CMPE443", "CMPE451", "CMPE492"]),
    ("curriculum", f"I follow the pre-2025 CMPE curriculum and passed: {JUNIOR}. How many HSS electives do I still need?", "one number", "number", 1),
    # HSS electives
    ("hss", "PHIL131 üniversitenin HSS listesinde var mı?", YN, "yesno", bool(q("SELECT 1 FROM hss_course WHERE code='PHIL131'"))),
    ("hss", "Bu dönem açılan ve HSS listesinde olan, Japon animasyonu hakkındaki dersin kodu ne?", "ders kodu", "set", ["FILM431"]),
    ("hss", "Which courses with a LAW code are on the HSS list and offered this term?", "comma-separated course codes", "set",
     [c for (c,) in q("SELECT DISTINCT code FROM section WHERE term=? AND code LIKE 'LAW%' AND code IN (SELECT code FROM hss_course)", TERM)]),
    ("hss", "CMPE öğrencisiyim, bu dönem CMPE443.01 alıyorum. Onunla çakışmayan, final sınavı aynı saatte olmayan ve benim bölümüme kapalı olmayan bir HSS dersi (section) öner.", SEC, "any", hss_that_fit("CMPE443.01")),
    ("hss", "I'm a CMPE student taking CMPE322.01, CMPE343.01 and IE310.01. Suggest one HSS section that adds no conflict, has no final at the same time as these, and is open to my department.", "section, e.g. CMPE150.02", "any",
     hss_that_fit("CMPE322.01", "CMPE343.01", "IE310.01")),
    # offering history
    ("history", "2022/2023 güz döneminde CMPE250'yi kim verdi?", "ad soyad", "name", instructor("CMPE250", "2022/2023-1")),
    ("history", "In which season is CMPE443 normally offered?", "FALL, SPRING or BOTH", "text",
     {(1,): "FALL", (2,): "SPRING", (1, 2): "BOTH"}[tuple(s for (s,) in q("SELECT DISTINCT season FROM section JOIN term USING(term) WHERE code='CMPE443' AND season<3 ORDER BY 1"))]),
    ("history", "CMPE350 en son hangi dönemde açıldı?", "dönem, örn. 2023/2024-1 (1 güz, 2 bahar)", "text", one("SELECT MAX(term) FROM section WHERE code='CMPE350'")),
    ("history", "How many different people taught CMPE300 from 2020/2021 fall up to and including this term?", "one number", "number", one("SELECT COUNT(DISTINCT instructor) FROM section WHERE code='CMPE300'")),
    # final exams
    ("finals", "CMPE322 finali hangi tarihte?", "YYYY-AA-GG", "text", section("CMPE322.01")["exam"][0]),
    ("finals", "What time does the CMPE443 final start?", "HH:MM", "text", one("SELECT substr(time, 1, 5) FROM exam WHERE term=? AND kind='final' AND code='CMPE443'", TERM)),
    ("finals", "CMPE250 finali hangi salonda ya da salonlarda?", "virgülle ayrılmış salonlar", "rooms", final_rooms("CMPE250")),
    ("finals", "CMPE362.01, CMPE322.01, CMPE343.01, IE310.01 alıyorum. Hangi gün iki finalim var?", "YYYY-AA-GG", "text",
     next(d for d in sorted({section(r)["exam"][0] for r in ("CMPE362.01", "CMPE322.01", "CMPE343.01", "IE310.01")})
          if sum(section(r)["exam"][0] == d for r in ("CMPE362.01", "CMPE322.01", "CMPE343.01", "IE310.01")) == 2)),
    # rooms
    ("rooms", "Pazartesi 09:00'da BM A2'de hangi section'ın dersi var?", SEC, "set",
     [f"{c}.{s}" for c, s in q("SELECT code, section FROM meeting m JOIN section s ON s.id=m.section_id WHERE term=? AND room='BM A2' AND day='M' AND slot=1", TERM)]),
    ("rooms", "Which NH classroom has no class on Tuesday from 14:00 to 16:00? Name one.", "room code, e.g. BM A2", "any", free_rooms("NH", "T", (6, 7))),
    # planning
    ("plan", "Birinci sınıf CMPE öğrencisiyim. MATH101, PHYS121, CHEM105, CMPE101 ve EC101 için çakışmasız bir program yap (kotası bölümüme açık section'lardan).", "virgülle ayrılmış 5 section", "plan",
     {"courses": FIRST_YEAR, "max_hours": 0}),
    ("plan", "Cuma günüm tamamen boş olsun istiyorum. MATH101, PHYS121, CHEM105, CMPE101, EC101 derslerinden hangisi bu yüzden alınamaz?", "ders kodu", "set",
     [c for c in FIRST_YEAR if all(any(d == "F" for d, _ in a) for r in refs_of(c) for a in attendances(r))]),
    ("plan", "I'm a CMPE student. Give me one section each for CMPE220, MATH201, EE210 and PHYS201 with no time conflicts.", "4 comma-separated sections", "plan",
     {"courses": ["CMPE220", "MATH201", "EE210", "PHYS201"], "max_hours": 0}),
    ("plan", "CMPE443.01'i almak zorundayım, CMPE250, IE310 ve MATH202'den de birer section istiyorum. En az çakışmalı programda haftada kaç saat çakışma olur?", NUM, "number",
     min(conflict_hours("CMPE443.01", *p) for p in product(refs_of("CMPE250"), refs_of("IE310"), refs_of("MATH202")))),
]


def main() -> None:
    items = [
        {"id": i, "category": c, "question": text, "format": fmt, "kind": kind, "answer": key}
        for i, (c, text, fmt, kind, key) in enumerate(QUESTIONS, 1)
    ]
    (HERE / "questions.json").write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n", "utf-8")
    with (HERE / "answer_key.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "category", "question", "expected", "checked_by"])
        for it in items:
            a = it["answer"]
            shown = ("EVET" if a else "HAYIR") if isinstance(a, bool) else json.dumps(a, ensure_ascii=False) if isinstance(a, dict) else \
                f"one of {len(a)}: {', '.join(a[:8])} ..." if it["kind"] == "any" else ", ".join(a) if isinstance(a, list) else a
            w.writerow([it["id"], it["category"], it["question"], shown, ""])
    print(len(items), "questions")


if __name__ == "__main__":
    main()
