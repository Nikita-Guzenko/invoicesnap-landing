#!/usr/bin/env python3
"""Go-live gate, browser part (blueprint gates 2 and 3; NIK-547, 8 Nov 2026).

Usage: python3 gate_browser.py --base http://127.0.0.1:8000 /invoice-template/plumbing/ [more paths] [--shots DIR]
Exit 0 = every page passed. Needs: python playwright with Chromium, pdftotext, openpyxl.

For each page, in a real Chromium: clear the form, type marker values, add one line, download PDF, Word, Excel and the
blank PDF, then open the real files:
- pdftotext must find customer, number and total, and no letter of the page's sample text may be lost (gate 3);
- the Word file must parse and hold the same values (no Microsoft Word on this machine);
- on one page of each document kind, LibreOffice opens the Word and Excel files, if it is on the machine: see soffice();
- openpyxl must open the Excel file, and its cached total must equal the page total;
- no network request may hold a typed marker: this proves the "stays in your browser" line on the page;
- the live paper must match the server paper on load, and the phone layout must not scroll sideways;
- the law fmt block must print money as the browser's Intl does (tool_pages.money vs Intl.NumberFormat), decimals included;
- a page whose text is all Latin-1 (WinAnsi) must load no PDF font from /assets/fonts/ (NIK-865, 5 Dec 2026).
Amounts are compared in the currency's minor unit: law fmt.decimals (0 for JPY, KRW), else 2.
A tool that cannot run is a failure, not a pass. PDF downloads may wait for a font fetch: each download waits up to 20 s.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import tool_pages

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CUSTOMER, NUMBER = "Gate Customer Mx7731", "GT-77313"
OFFICE_PATHS: set[str] = set()  # Filled in run(): one page per document kind opens in LibreOffice. Each open takes about 10 s.


WINANSI_EXTRA = set("€–—•„“”‘’…™ŠšŒœŽžŸ")


def winansi(text: str) -> bool:
    """True when base Helvetica + WinAnsi shows every letter, as winAnsi() in tool.js; NBSP, NNBSP and thin space print as spaces."""
    return all(ord(c) <= 255 or c in WINANSI_EXTRA or c in "\u202f\u2009" for c in text)


def round_to(value, law: dict) -> Decimal:
    return Decimal(str(value)).quantize(Decimal(1).scaleb(-tool_pages.decimals(law)), rounding=ROUND_HALF_UP)


def amount_texts(value, law: dict) -> set[str]:
    """How an amount can appear in a file: the country's marks (tool_pages.local_number), US marks, and the old swapped marks."""
    v = round_to(value, law)
    us = f"{v:,f}"
    return {tool_pages.local_number(v, law), us, us.replace(",", "X").replace(".", ",").replace("X", ".")}


BIDI_MARKS = re.compile(r"[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]")
# NIK-866 (6 Dec 2026): Arabic Lam-Alef PDF ligature glyphs map to single-codepoint Presentation Forms U+FEF5..U+FEFC
# so Poppler's RTL reversal never flips the pair to "ال"; decompose only those 8 ligatures here (never full NFKC, which alters JPY ￥).
LAM_ALEF = str.maketrans({0xFEF5: "لآ", 0xFEF6: "لآ", 0xFEF7: "لأ", 0xFEF8: "لأ", 0xFEF9: "لإ", 0xFEFA: "لإ", 0xFEFB: "لا", 0xFEFC: "لا"})


def has_amount(text: str, value, law: dict) -> bool:
    return any(a in flat(text) for a in amount_texts(value, law))


def flat(text: str) -> str:
    return " ".join(BIDI_MARKS.sub("", text).replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ").split())


def has_money(text: str, value, law: dict) -> bool:
    """The full money text in the country's form, symbol included ("￥8", "8,42 $"). Review round 1 (5 Dec 2026): a bare "8"
    is in every yen PDF ("8.25%", dates), and the US form let a fr-CA PDF print "110.42", so both checks could never fail."""
    # Review round 2 (6 Dec 2026): whole amounts only. A plain substring let the deposit "￥11" match inside the total "￥110".
    # NIK-866 (6 Dec 2026): Poppler pdftotext emits RTL currency either before or after digits (and may drop the space next to Arabic letters).
    v = round_to(value, law)
    hay = flat(text)
    raw_money = flat(tool_pages.money(v, law))
    want = re.escape(raw_money)
    if re.search(rf"(?<![\d.,٫٬]){want}(?![\d.,٫٬])", hay) is not None:
        return True
    # NIK-867: Poppler pdftotext -layout coalesces a space between two 1-char tokens ("8 ₫" -> "8₫").
    if " " in raw_money:
        parts = raw_money.split(" ")
        if len(parts) == 2 and len(parts[0]) == 1 and len(parts[1]) == 1:
            joined = re.escape(parts[0]) + r"\s*" + re.escape(parts[1])
            if re.search(rf"(?<![\d.,٫٬]){joined}(?![\d.,٫٬])", hay) is not None:
                return True
    if law.get("dir") == "rtl":
        num = re.escape(flat(tool_pages.local_number(v, law)))
        sym = re.escape(flat(law["fmt"]["symbol"]))
        return (re.search(rf"(?<![\d.,٫٬]){num}\s*{sym}", hay) is not None
                or re.search(rf"{sym}\s*{num}(?![\d.,٫٬%])", hay) is not None)
    return False


def has_number(text: str, value, law: dict) -> bool:
    """A plain number as Excel shows it (no symbol): the country's form or the US form, as before NIK-865."""
    v = round_to(value, law)
    return any(a in flat(text) for a in (tool_pages.local_number(v, law), f"{v:,f}"))


def fmt_problems(page, law: dict, path: str) -> list[str]:
    """The server paper prints money with the law fmt block, the live paper with Intl: they must agree, or the paper jumps on load."""
    probe = [1234.5, 1234567.891, 60, 0.5]
    got = page.evaluate("""([loc,cur,dec,vals])=>{const m=new Intl.NumberFormat(loc,{style:'currency',currency:cur,minimumFractionDigits:dec,maximumFractionDigits:dec}),
      u=new Intl.NumberFormat(loc,{style:'currency',currency:cur,minimumFractionDigits:dec,maximumFractionDigits:Math.max(dec,4)}),n=new Intl.NumberFormat(loc,{maximumFractionDigits:2});
      return {minor:new Intl.NumberFormat('en',{style:'currency',currency:cur}).resolvedOptions().maximumFractionDigits,
        money:vals.map(v=>m.format(v)),unit:vals.map(v=>u.format(v)),num:vals.map(v=>n.format(v))}}""", [law["locale"], law["currency"], tool_pages.decimals(law), probe])
    out = []
    # More decimals than the currency has (JPY with 2) is wrong; fewer is a choice (TWD prices are whole dollars: decimals 0).
    if tool_pages.decimals(law) > got["minor"]:
        out.append(f"gate 2: {law['currency']} has {got['minor']} decimals, the law fmt says {tool_pages.decimals(law)}: set fmt.decimals in data/law/{law['locale']}.json")
    want = {"money": [tool_pages.money(v, law) for v in probe], "unit": [tool_pages.money(v, law, unit=True) for v in probe],
            "num": [tool_pages.thousands(v, law) for v in probe]}
    for kind, values in want.items():
        for server, browser in zip(values, got[kind]):
            if flat(server) != flat(browser):
                out.append(f"gate 2: law fmt prints {server!r}, the browser prints {browser!r}: fix fmt (symbol, after, space, thousands, decimal, "
                           f"group_min) in data/law/{law['locale']}.json")
                return out
    return out


def pdf_text(path: Path) -> str:
    return BIDI_MARKS.sub("", subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, timeout=60, check=True).stdout).translate(LAM_ALEF)


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        if z.testzip():
            raise ValueError("bad zip")
        root = ET.fromstring(z.read("word/document.xml"))
        ET.fromstring(z.read("[Content_Types].xml"))
    return " ".join(t.text or "" for t in root.iter(f"{W}t"))


def xlsx_values(path: Path) -> list:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    return [c for row in wb.active.iter_rows(values_only=True) for c in row if c not in (None, "")]


def soffice() -> str | None:
    """A real office program, to prove that the files open. Not installed by a package here: AppImage extracted to ~/.cache/lo (9 Nov 2026)."""
    local = Path.home() / ".cache/lo/squashfs-root/opt/libreoffice25.8/program/soffice"
    return shutil.which("soffice") or shutil.which("libreoffice") or (str(local) if local.exists() else None)


def strip_cache(path: Path, out: Path) -> Path:
    """The same xlsx without cached formula values. LibreOffice prints a cached value as it is, so a check on the cache could not see a
    wrong formula (review, 9 Nov 2026). Without the cache it must calculate."""
    target = out / ("nocache-" + path.name)
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(target, "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data = re.sub(rb"</f><v>[^<]*</v>", b"</f>", data)
            dst.writestr(name, data)
    return target


def fixed_case(page, cfg: dict, base_problems: list[str], out: Path, office: bool) -> None:
    """Known input, expected values worked out here and not taken from the page: $50 labor + $102 parts, 8.25% tax. 102 x 8.25% = 8.415."""
    if not page.locator('[data-f="rate"]').count():
        return  # A law record with tax modes has its own rates.
    page.click("#clear")
    page.fill('[data-f="custName"]', "Fixed Case")
    rows = page.locator("#items .row")
    split = cfg["split"]
    first = rows.nth(0)
    first.locator('[data-i="d"]').fill("Fixed part")
    first.locator('[data-i="q"]').fill("1")
    first.locator('[data-i="r"]').fill("102")
    if split:
        first.locator('[data-i="k"]').select_option("M")
        second = rows.nth(1)
        second.locator('[data-i="d"]').fill("Fixed labor")
        second.locator('[data-i="q"]').fill("1")
        second.locator('[data-i="r"]').fill("$50.00")
        second.locator('[data-i="k"]').select_option("L")
        page.locator('[data-f="taxOn"][value="parts"]').check()
    page.fill('[data-f="rate"]', "8.25%")
    # NIK-865, 5 Dec 2026: the minor unit comes from the law (0 for yen and won), so 8.415 is 8.42, or 8 in yen.
    law = cfg["law"]
    net = Decimal(152 if split else 102)
    tax = round_to(Decimal(102) * Decimal("8.25") / 100, law)
    want = {"tax": tax, "gross": net + tax}
    if cfg["kind"] == "estimate":
        page.fill('[data-f="depositPct"]', "10")
        want["deposit"] = round_to((net + tax) / 10, law)
    else:
        page.fill('[data-f="paid"]', "10")
        want["balance"] = net + tax - 10
    with page.expect_download(timeout=20000) as info:
        page.click("#dl-pdf")
    pdf = out / "fixed.pdf"
    info.value.save_as(pdf)
    text = pdf_text(pdf)
    # 5 Dec 2026: known arithmetic stays independent; PDF punctuation follows the country, not this machine's locale.
    for name, value in want.items():
        if not has_money(text, value, law):
            base_problems.append(f"gate 2: fixed case: PDF lacks {name} {tool_pages.money(round_to(value, law), law)}")
    with page.expect_download(timeout=20000) as info:
        page.click("#dl-xlsx")
    book = out / "fixed.xlsx"
    info.value.save_as(book)
    if office:
        opened = office_text(strip_cache(book, out), out)
        for name, value in want.items():
            if not has_number(opened, value, law):
                base_problems.append(f"gate 2: fixed case: Excel formulas give no {name} {round_to(value, law)}: {squash(opened)[-200:]}")
    # Two lines of 3 x 0.335: each rounds to 1.01, so the total is 2.02. Without ROUND per line the sum is 2.01, while the PDF says 2.02.
    if office:
        page.fill('[data-f="rate"]', "0")
        for index in (2, 3):
            row = rows.nth(index)
            row.locator('[data-i="d"]').fill("Fraction line")
            row.locator('[data-i="q"]').fill("3")
            row.locator('[data-i="r"]').fill("0.335")
        with page.expect_download(timeout=20000) as info:
            page.click("#dl-xlsx")
        info.value.save_as(out / "round.xlsx")
        total = net + 2 * round_to(Decimal("1.005"), law)
        opened = office_text(strip_cache(out / "round.xlsx", out), out)
        if not has_number(opened, total, law):
            base_problems.append(f"gate 2: fixed case: Excel line rounding gives no total {round_to(total, law)}")
    # A long note must reach the PDF in full, over more pages. The end word proves that nothing fell off the page.
    if page.locator('[data-f="terms"]').count():
        page.fill('[data-f="terms"]', " ".join(f"w{i}" for i in range(2500)) + " LongNoteEnd")
        with page.expect_download(timeout=20000) as info:
            page.click("#dl-pdf")
        info.value.save_as(out / "long.pdf")
        if "LongNoteEnd" not in pdf_text(out / "long.pdf"):
            base_problems.append("gate 2: a long note did not reach the PDF in full")


def office_text(path: Path, out: Path) -> str:
    """Open the file in LibreOffice, save it as PDF, return the text."""
    exe = soffice()
    subprocess.run([exe, "--headless", f"-env:UserInstallation=file://{out}/lo-profile", "--convert-to", "pdf", "--outdir", str(out / "lo"), str(path)],
                   capture_output=True, timeout=120, check=True)
    return pdf_text(out / "lo" / (path.stem + ".pdf"))


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", BIDI_MARKS.sub("", text).replace(" ", " ").replace(" ", " ")).strip()


def check_page(ctx, base: str, path: str, out: Path, shots: Path | None) -> list[str]:
    problems: list[str] = []
    page = ctx.new_page()
    requests: list[str] = []
    page.on("request", lambda r: requests.append(r.url + " " + (r.post_data or "")))
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    # CSP failures must fail the real download gate, not disappear in the console.
    page.on("console", lambda msg: errors.append(msg.text) if 'Content Security Policy' in msg.text else None)
    try:
        page.goto(base + path, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_function("window.__invoice!==undefined", timeout=20000)
    except Exception as err:  # A page that cannot load must fail the gate, whatever the reason.
        page.close()
        return [f"gate 2: page did not load: {str(err)[:200]}"]
    live_paper = squash(page.evaluate("document.getElementById('paper').textContent"))
    # Always compare with the HTML as served. A deferred script runs before DOMContentLoaded, so the paper read above is
    # usually the live one already, and comparing it with itself proved nothing (found 5 Dec 2026, NIK-865).
    raw = page.evaluate("fetch(location.href).then(r=>r.text())")
    doc = squash(page.evaluate("t=>{const d=new DOMParser().parseFromString(t,'text/html');return d.getElementById('paper').textContent}", raw))
    # Dates differ by design: tool.js sets a fresh document to the reader's local day (NIK-862). Mask every date in the law's order.
    # tool_pages.paper_html renders the "rate" tax type only; a "modes" record (tests/fixtures/de-DE.law.json) gets its tax lines
    # and notes from tool.js, so its server paper is a shorter draft. No live record uses modes (5 Dec 2026).
    law_cfg = json.loads(page.evaluate("document.getElementById('tool-cfg').textContent"))["law"]
    fmt = law_cfg["dateFmt"]
    day = re.compile("".join({"Y": r"\d{4}", "M": r"\d{2}", "D": r"\d{2}"}.get(c, re.escape(c)) for c in fmt))
    doc, live = day.sub("<date>", doc), day.sub("<date>", live_paper)
    if doc != live and law_cfg["tax"]["type"] == "rate":
        at = next((i for i, (a, b) in enumerate(zip(doc, live)) if a != b), min(len(doc), len(live)))
        problems.append(f"server paper differs from live paper: {doc[max(0, at - 40):at + 80]!r} / {live[max(0, at - 40):at + 80]!r}")
    cfg = json.loads(page.evaluate("document.getElementById('tool-cfg').textContent"))
    law = cfg["law"]
    problems += fmt_problems(page, law, path)
    # Form controls (choices, day counts, rates) never print as text: "all" from taxOn made a CJK page "lose" the letter l (NIK-865, 5 Dec 2026).
    controls = ("date", "svc", "start", "taxOn", "mode", "kind", "dueDays", "validDays", "rate", "depositPct", "paid")
    sample_text = " ".join(str(v) for k, v in cfg["sample"].items() if isinstance(v, str) and k not in controls)
    sample_text += " " + " ".join(str(i["d"]) for i in cfg["sample"]["items"])
    with page.expect_download(timeout=20000) as sample_dl:
        page.click("#dl-pdf")
    sample_pdf = out / "sample.pdf"
    sample_dl.value.save_as(sample_pdf)
    got = pdf_text(sample_pdf)
    lost = sorted({c for c in sample_text if c.isalpha() and c not in got})
    if lost:
        problems.append(f"gate 3: PDF lost letters of the locale: {' '.join(lost)[:80]}")
    for word in cfg["sample"]["items"][0]["d"].split()[:2]:
        if word not in got:
            problems.append(f"gate 3: PDF lost the word {word!r}")
    page.click("#clear")
    page.fill('[data-f="bizName"]', "Gate Business")
    page.fill('[data-f="custName"]', CUSTOMER)
    page.fill('[data-f="no"]', NUMBER)
    if cfg["kind"] == "estimate":
        page.fill('[data-f="scope"]', "Gate scope text")
        page.fill('[data-f="depositPct"]', "10")
    first = page.locator("#items .row").first
    first.locator('[data-i="d"]').fill("Gate work line")
    first.locator('[data-i="q"]').fill("2")
    first.locator('[data-i="u"]').fill("each")
    first.locator('[data-i="r"]').fill("123.45")
    add = page.locator("button[data-add]")
    added = None
    if add.count():
        added = json.loads(add.first.get_attribute("data-add"))
        add.first.click()
        paper = squash(page.locator("#paper").inner_text())
        if added[0] not in paper:
            problems.append(f"Add button did not put {added[0]!r} on the paper")
    state = page.evaluate("window.__invoice.totals()")
    total = state["gross"]
    shown = squash(page.locator("[data-total]").first.text_content() or "")
    total_text = tool_pages.local_number(round_to(total, law), law)
    if not has_amount(shown, total, law):
        problems.append(f"gate 2: the page shows total {shown}, expected {total_text}")
    files = {}
    for kind, button in (("pdf", "#dl-pdf"), ("docx", "#dl-docx"), ("xlsx", "#dl-xlsx"), ("blank", "#dl-blank")):
        with page.expect_download(timeout=20000) as info:
            page.click(button)
        files[kind] = out / f"{kind}-{info.value.suggested_filename}"
        info.value.save_as(files[kind])
    text = pdf_text(files["pdf"])
    for needle in (CUSTOMER, NUMBER):
        if needle not in text:
            problems.append(f"gate 2: PDF lacks {needle!r}")
    if not has_amount(text, total, law):
        problems.append(f"gate 2: PDF lacks the total {total_text}")
    try:
        word = docx_text(files["docx"])
        for needle in (CUSTOMER, NUMBER):
            if needle not in word:
                problems.append(f"gate 2: Word file lacks {needle!r}")
        if not has_amount(word, total, law):
            problems.append(f"gate 2: Word file lacks the total {total_text}")
    except Exception as err:
        problems.append(f"gate 2: Word file does not open: {err}")
    try:
        values = xlsx_values(files["xlsx"])
        if CUSTOMER not in values or NUMBER not in values:
            problems.append("gate 2: Excel file lacks customer or number")
        if not any(isinstance(v, (int, float)) and abs(v - total) < 0.005 for v in values):
            problems.append(f"gate 2: Excel file lacks the total {total}")
    except Exception as err:
        problems.append(f"gate 2: Excel file does not open: {err}")
    if soffice() and path in OFFICE_PATHS:
        for kind in ("docx", "xlsx"):
            try:
                opened = office_text(files[kind], out)
                for needle in (CUSTOMER, NUMBER):
                    if needle not in opened:
                        problems.append(f"gate 2: {kind} opened in LibreOffice, but lacks {needle!r}")
                if not has_amount(opened, total, law):
                    problems.append(f"gate 2: {kind} opened in LibreOffice, but lacks the total {total_text}")
            except Exception as err:
                problems.append(f"gate 2: LibreOffice could not open the {kind} file: {str(err)[:160]}")
    blank = pdf_text(files["blank"])
    if CUSTOMER in blank:
        problems.append("gate 2: the blank PDF holds typed data")
    labels = cfg["law"]["ui"]
    # NIK-959: the number label of this page's own document kind (a receipt prints rcpt_no, from the page's form.ui).
    number_label = {"estimate": labels["est_no"], "receipt": labels.get("rcpt_no")}.get(cfg["kind"]) or labels["inv_no"]
    if number_label not in blank:
        problems.append("gate 2: the blank PDF has no number label, so it cannot be filled in")
    if "0.00" in blank or "0,00" in blank or "٠٫٠٠" in blank:
        problems.append("gate 2: the blank PDF prints zero amounts")
    office = bool(soffice()) and path in OFFICE_PATHS
    if path in OFFICE_PATHS and not soffice():
        problems.append("gate 2: could not look, no LibreOffice on this machine")
    try:
        fixed_case(page, cfg, problems, out, office)
    except Exception as err:
        problems.append(f"gate 2: fixed case did not run: {str(err)[:200]}")
    # NIK-865: a Latin-1 page must not pay for a CJK font. Only text outside WinAnsi may fetch one (tool.js FONTS).
    words = [v for v in cfg["sample"].values() if isinstance(v, str)] + [str(i.get(k, "")) for i in cfg["sample"]["items"] for k in ("d", "u")]
    words += [v for v in law["ui"].values() if isinstance(v, str)] + [money_text for money_text in (tool_pages.money(1234.5, law),)]
    fonts = [r for r in requests if "/assets/fonts/" in r]
    if winansi(" ".join(words)) and fonts:
        problems.append(f"gate 2: a Latin-1 page loaded a PDF font: {fonts[0][:120]}")
    markers = (CUSTOMER, NUMBER, "Gate Business", "Gate work line", "Gate scope text", "Fixed Case", "LongNoteEnd")
    leaks = [r[:120] for r in requests if any(m in r or m.replace(" ", "+") in r or m.replace(" ", "%20") in r for m in markers)]
    if leaks:
        problems.append(f"privacy: a request holds a typed value: {leaks[0]}")
    if errors:
        problems.append(f"JavaScript error: {errors[0][:160]}")
    page.close()
    return problems


def overflow(browser, base: str, path: str, shots: Path | None) -> list[str]:
    problems = []
    for name, width, height, mobile in (("phone", 390, 844, True), ("desktop", 1366, 900, False)):
        ctx = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile, device_scale_factor=2 if mobile else 1)
        page = ctx.new_page()
        page.goto(base + path, wait_until="load", timeout=60000)
        wide = page.evaluate("document.documentElement.scrollWidth-window.innerWidth")
        if wide > 0:
            problems.append(f"layout: {name} page scrolls sideways by {wide} px")
        small = page.evaluate("[...document.querySelectorAll('main button,main a.btn')].filter(b=>b.offsetParent&&b.getBoundingClientRect().height<24).length")
        if small:
            problems.append(f"layout: {name}: {small} controls are under 24 px")
        if shots:
            shots.mkdir(parents=True, exist_ok=True)
            slug = path.strip("/").replace("/", "-") or "home"
            page.screenshot(path=str(shots / f"{slug}-{name}-fold.png"))
            page.screenshot(path=str(shots / f"{slug}-{name}-full.png"), full_page=True)
        ctx.close()
    return problems


def run(base: str, paths: list[str], shots: Path | None = None) -> dict[str, list[str]]:
    """Path -> problems. Missing tools fail every page."""
    missing = [t for t in ("pdftotext",) if not shutil.which(t)]
    try:
        from playwright.sync_api import sync_playwright
        import openpyxl  # noqa: F401
    except ImportError as err:
        missing.append(str(err))
    if missing:
        return {p: [f"gate 2: could not look, missing {missing}"] for p in paths}
    results: dict[str, list[str]] = {}
    OFFICE_PATHS.clear()
    OFFICE_PATHS.update(p for p in paths if p in ("/invoice-template/plumbing/", "/estimate-template/roofing/", "/invoice-template/consulting/"))
    work = Path(tempfile.mkdtemp(dir=Path.home() / ".cache", prefix="invoicesnap-gate-"))  # /tmp is RAM on this machine.
    try:
        with sync_playwright() as pw:
            # channel="chrome": the machine Chrome. The pip Playwright can ask for a newer Chromium than is on disk (seen 8 Nov 2026:
            # wants build 1223, disk has 1200), and that must not stop a release.
            browser = pw.chromium.launch(headless=True, channel="chrome")
            ctx = browser.new_context(accept_downloads=True, viewport={"width": 1280, "height": 900})
            for path in paths:
                folder = work / path.strip("/").replace("/", "-")
                folder.mkdir(parents=True, exist_ok=True)
                try:
                    results[path] = check_page(ctx, base, path, folder, shots) + overflow(browser, base, path, shots)
                except Exception as err:  # One broken page must not hide the others.
                    results[path] = [f"gate 2: browser run failed: {str(err)[:300]}"]
            browser.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", required=True)
    parser.add_argument("--shots", type=Path)
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args()
    results = run(args.base.rstrip("/"), args.paths, args.shots)
    bad = 0
    for path, problems in results.items():
        for line in problems:
            print(f"FAIL {path}: {line}")
            bad += 1
    print(f"browser gate: {len(results)} pages, {bad} problem(s)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
