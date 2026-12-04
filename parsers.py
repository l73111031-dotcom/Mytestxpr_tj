"""Turli formatdagi test fayllarini yagona tuzilmaga o'giradi:
{"title": str, "questions": [{"q": str, "options": [str], "correct": [int]}], "skipped": int}"""
import json, re, zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

LET = "ABCDEFGHIJ"
OPT_PREFIX = re.compile(r"^\s*[A-Ja-j]\s*[.)]\s+")
Q_NUM = re.compile(r"^\s*\d+\s*[.)]\s+")
MARK = re.compile(r"^\s*([+\-*])\s*(.*)$")
ANS_LINE = re.compile(r"^\s*(?:javob|ответ|answer|ans|to['’`]?g['’`]?ri|togri)\s*[:=\-]\s*(.+?)\s*$", re.I)
SUPPORTED = {".txt", ".docx", ".xml", ".xlsx", ".json", ".mtx", ".mxl"}


class ParseError(ValueError):
    pass


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def parse_answer(s: str, n: int) -> list[int]:
    out = set()
    for tok in re.split(r"[,;\s]+", s.strip()):
        tok = tok.strip(". )")
        if not tok:
            continue
        if tok.isdigit():
            if 1 <= int(tok) <= n:
                out.add(int(tok) - 1)
        elif all(ch.upper() in LET for ch in tok):
            for ch in tok:
                i = LET.index(ch.upper())
                if i < n:
                    out.add(i)
    return sorted(out)


# ---------- TXT / DOCX ----------
def _kind(line: str) -> str:
    if ANS_LINE.match(line):
        return "ans"
    if MARK.match(line) or OPT_PREFIX.match(line):
        return "opt"
    return "q"


def parse_text(text: str) -> dict:
    qs, skipped = [], 0
    st = {"q": [], "opts": [], "ans": None}

    def flush():
        nonlocal skipped
        q_lines, opts, ans = st["q"], st["opts"], st["ans"]
        st.update(q=[], opts=[], ans=None)
        if not q_lines and not opts and ans is None:
            return
        if q_lines:
            q_lines[0] = Q_NUM.sub("", q_lines[0], 1)
        q = " ".join(q_lines).strip()
        texts = [t for t, _ in opts]
        correct = [i for i, (_, c) in enumerate(opts) if c]
        if ans is not None:
            correct = parse_answer(ans, len(texts)) or correct
        if q and len(texts) >= 2 and correct:
            qs.append({"q": q, "options": texts, "correct": correct})
        else:
            skipped += 1

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        k = _kind(line)
        if k == "q":
            if st["opts"] or st["ans"] is not None:
                flush()
            st["q"].append(line)
        elif k == "opt":
            m = MARK.match(line)
            correct, s = (m.group(1) in "+*", m.group(2)) if m else (False, line)
            st["opts"].append((OPT_PREFIX.sub("", s, 1).strip(), correct))
        else:
            st["ans"] = ANS_LINE.match(line).group(1)
    flush()
    return {"title": None, "questions": qs, "skipped": skipped}


def parse_docx(path: Path) -> dict:
    from docx import Document
    d = Document(str(path))
    lines = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            cells, seen = [], set()
            for c in row.cells:
                if id(c._tc) in seen:
                    continue
                seen.add(id(c._tc))
                if c.text.strip():
                    cells.append(c.text.strip())
            if len(cells) < 3:
                continue
            lines.append(cells[0])
            last = cells[-1]
            if len(cells) >= 4 and re.fullmatch(r"[A-Ja-j](\s*,\s*[A-Ja-j])*", last):
                for i, c in enumerate(cells[1:-1]):
                    lines.append(f"{LET[i]}) {c}")
                lines.append(f"Javob: {last}")
            else:
                lines.extend(cells[1:])
    return parse_text("\n".join(lines))


# ---------- XML ----------
Q_TAGS = {"question", "q", "quest", "qst", "task", "вопрос"}
O_TAGS = {"option", "answer", "variant", "a", "ans", "opt", "choice", "вариант", "ответ"}
TEXT_TAGS = {"text", "title", "name", "q", "body", "qtext", "value", "вопрос"}
YES = {"1", "true", "yes", "+", "y", "t", "да"}
CORR_ATTRS = ("correct", "right", "true", "iscorrect", "is_correct", "istrue", "verno", "правильный")
SCORE_ATTRS = ("score", "points", "weight", "ball", "балл")


def _ln(e) -> str:
    return e.tag.split("}")[-1].lower() if isinstance(e.tag, str) else ""


def _etext(e) -> str:
    for a in ("text", "title", "name", "q", "value"):
        if (e.get(a) or "").strip():
            return e.get(a).strip()
    if (e.text or "").strip():
        return e.text.strip()
    for c in e:
        if _ln(c) in TEXT_TAGS and "".join(c.itertext()).strip():
            return "".join(c.itertext()).strip()
    return ""


def _is_correct(e) -> bool:
    for a in CORR_ATTRS:
        if (e.get(a) or "").strip().lower() in YES:
            return True
    for a in SCORE_ATTRS:
        try:
            if float(e.get(a) or 0) > 0:
                return True
        except ValueError:
            pass
    for c in e:
        if _ln(c) in ("correct", "right") and (c.text or "").strip().lower() in YES:
            return True
    return False


def parse_xml_bytes(data: bytes) -> dict:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ParseError(f"XML noto'g'ri: {e}")
    qs, skipped = [], 0
    for el in root.iter():
        if _ln(el) not in Q_TAGS:
            continue
        opt_els = [c for c in el if _ln(c) in O_TAGS] or \
                  [d for d in el.iter() if d is not el and _ln(d) in O_TAGS]
        if not opt_els:
            continue
        texts = [_etext(o) for o in opt_els]
        correct = [i for i, o in enumerate(opt_els) if _is_correct(o)]
        if not correct:
            for a in ("correct", "answer", "right", "javob"):
                if el.get(a):
                    correct = parse_answer(el.get(a), len(texts))
                    break
        q = _etext(el)
        if q and len([t for t in texts if t]) >= 2 and correct:
            qs.append({"q": q, "options": texts, "correct": correct})
        else:
            skipped += 1
    title = root.get("title") or root.get("name")
    if not title:
        for c in root:
            if _ln(c) in ("title", "name") and (c.text or "").strip():
                title = c.text.strip()
    return {"title": title, "questions": qs, "skipped": skipped}


# ---------- XLSX / JSON ----------
def parse_xlsx(path: Path) -> dict:
    from openpyxl import load_workbook
    ws = load_workbook(path, read_only=True, data_only=True).active
    qs, skipped = [], 0
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i == 0 or not row or not row[0]:
            continue
        ans = str(row[-1] or "")
        options = [str(c) for c in row[1:-1] if c is not None and str(c).strip()]
        correct = parse_answer(ans, len(options))
        if len(options) >= 2 and correct:
            qs.append({"q": str(row[0]), "options": options, "correct": correct})
        else:
            skipped += 1
    return {"title": None, "questions": qs, "skipped": skipped}


def parse_json(data: bytes) -> dict:
    d = json.loads(_decode(data))
    qs = []
    for q in d["questions"]:
        c = q["correct"] if isinstance(q["correct"], list) else [q["correct"]]
        qs.append({"q": q["q"], "options": [str(o) for o in q["options"]], "correct": sorted(c)})
    return {"title": d.get("title"), "questions": qs, "skipped": 0}


# ---------- Kirish nuqtasi ----------
def parse_file(path) -> dict:
    path = Path(path)
    ext = path.suffix.lower()
    data = path.read_bytes()
    try:
        if ext == ".txt":
            res = parse_text(_decode(data))
        elif ext == ".docx":
            res = parse_docx(path)
        elif ext == ".xml":
            res = parse_xml_bytes(data)
        elif ext == ".xlsx":
            res = parse_xlsx(path)
        elif ext == ".json":
            res = parse_json(data)
        elif ext in (".mtx", ".mxl"):
            if data[:7] == b"MyTestX":
                raise ParseError("Bu MyTestX ning shifrlangan fayli, uni o'qib bo'lmaydi. Dasturdan XML/TXT/Word qilib eksport qiling.")
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as z:
                    names = [n for n in z.namelist() if n.lower().endswith(".xml")]
                    if not names:
                        raise ParseError("Arxiv ichida XML topilmadi.")
                    data = z.read(names[0])
            res = parse_xml_bytes(data)
        else:
            raise ParseError("Bu fayl turi qo'llab-quvvatlanmaydi.")
    except ParseError:
        raise
    except Exception as e:
        raise ParseError(f"Faylni o'qib bo'lmadi: {e}")
    res["title"] = res["title"] or path.stem
    return res
