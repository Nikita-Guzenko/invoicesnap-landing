#!/usr/bin/env python3
"""End-to-end test of the go-live gate for the free tool pages (NIK-547, NIK-548; 9 Nov 2026). Real build, real HTTP, real Chrome.

Usage: python3 tests/test_tool_gate.py     (about 3 minutes; needs Google Chrome, pdftotext, openpyxl)

1. A German page on a de-DE law record builds live and passes the browser gate. Proof that a country is data, not code.
2. Gate 5 passes on the record data/law/<locale>.review.json. With the record missing, or with one fact unchecked, the page is blocked with noindex.
3. Arabic (`ar-SA`) and Hebrew (`he-IL`) RTL pages pass the browser gate with `dir="rtl"`, Arabic contextual shaping + Lam-Alef ligatures,
   embedded NotoSansArabic/NotoSansHebrew subsets and Arabic-Indic/ILS money formatting; Polish/Turkish Latin-Extended pages pass on
   NotoSansLatinExt (NIK-866, 6 Dec 2026).
3c. Devanagari (`hi`), Thai (`th`), Greek (`el`), Cyrillic (`ru`, `uk`), Vietnamese (`vi`), and Latin-Extended (`sk`, `hr`) pass on
    embedded subsets + lazy HarfBuzz WASM (`hb.wasm`) for Devanagari/Thai, Indian lakhs/crores grouping, and graceful `hb.wasm` fallback (NIK-867).
3b. Japanese, Korean, Simplified and Traditional Chinese pages pass the browser gate on an embedded font subset (NIK-865, 5 Dec 2026):
    pdftotext finds the native customer, line and total, pdffonts shows an embedded subset, a Latin-1 page fetches no font,
    a failed font fetch still gives a PDF and a warning, and yen and won round to whole units in the PDF, Excel and paper.
4. Each data gate can fail, and the failed page leaves the sitemap and gets noindex.
5. Breaking the served tool makes the browser gate fail: wrong PDF, form data on the network, a broken Excel file.
6. check_site.py fails on bytes from the server that the gate forbids.
Fixture text is throwaway; it never goes live.
"""
from __future__ import annotations

import contextlib
import copy
import datetime
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fact_review  # noqa: E402
import gate_browser  # noqa: E402

FIX = ROOT / "tests/fixtures"
failures: list[str] = []
SOME_PAGE = "plumbing-invoice"
SOME_PATH = "/invoice-template/plumbing/"
TODAY = datetime.date.today().isoformat()  # A fixed date fails later: a check dated after it counts as a check from the future.


def expect(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f": {str(detail)[:500]}" if not ok else ""), flush=True)
    if not ok:
        failures.append(name)


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=500)


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def fixture_row(url: str, claim: str) -> dict:
    checks = [{"checker": name, "verdict": "confirmed", "date": TODAY, "quote": "fixture"} for name in ("fixture-a", "fixture-b")]
    return {"type": "fact", "claim": claim, "source_url": url, "source_fetched": TODAY, "checks": checks}


def make_data(tmp: Path) -> Path:
    data = tmp / "data"
    shutil.copytree(ROOT / "data", data)
    # NIK-864, 2026-12-05: fixture controls its locales; production launch gates validate every real page separately.
    for tool_file in (data / "tool-pages").glob("*.json"):
        if json.loads(tool_file.read_text(encoding="utf-8")).get("locale", "en") != "en":
            tool_file.unlink()
    for page_file in (data / "pages").glob("*.json"):
        value = json.loads(page_file.read_text(encoding="utf-8"))
        value["locales"] = {"en": value["locales"]["en"]}
        if value["id"] == "home":
            # Native tool breadcrumbs need real sitemap roots; fixture links target only its own pages (5 Dec 2026).
            for tag, title, path, introduction in (
                ("de", "Rechnungen: Teststartseite", "/de/rechnung-vorlage/sanitaer/",
                 "Diese Startseite gehört zur Prüfung des Rechnungsformulars. Öffnen Sie das Beispiel für Sanitärarbeiten, "
                 "tragen Sie die Angaben zum Auftrag ein und prüfen Sie die Vorschau. Die Beispielwerte dienen nur zur "
                 "Kontrolle der Berechnung. Laden Sie danach das Dokument als PDF, Word oder Excel herunter."),
                ("ar", "صفحة الفواتير التجريبية", "/ar/fatura/sibaka/",
                 "هذه الصفحة الرئيسية مخصصة لاختبار نموذج الفاتورة. افتح مثال أعمال السباكة ثم أدخل بيانات العمل والعميل "
                 "وراجع تفاصيل البنود في المعاينة. الأسماء والمبالغ الموجودة في المثال بيانات تجريبية للتحقق من الحساب "
                 "وليست أسعار خدمات مقترحة. بعد مراجعة البيانات يمكنك تنزيل المستند بصيغة PDF أو Word أو Excel."),
                ("he", "דף הבית לבדיקת הצעת מחיר", "/he/hatsaat/instalatsia/",
                 "דף בית זה מיועד לבדיקת טופס הצעת המחיר בעברית ובכיוון ימין לשמאל. פתחו את דוגמת האינסטלציה, הזינו "
                 "את פרטי העבודה והלקוח ובדקו את הפירוט בתצוגה המקדימה. השמות והסכומים בדוגמה הם נתוני בדיקה בלבד "
                 "ולא מחירי שוק. לאחר הבדיקה ניתן להוריד את המסמך כקובץ PDF, Word או Excel."),
                ("pl", "Strona testowa kosztorysu", "/pl/kosztorys/hydraulik/",
                 "Ta strona główna służy do sprawdzenia formularza kosztorysu z polskimi znakami diakrytycznymi i walutą zł. "
                 "Otwórz przykład usług hydraulicznych, wpisz dane zlecenia i klienta oraz sprawdź podgląd dokumentu. "
                 "Kwoty w przykładzie są fikcyjne i służą wyłącznie do sprawdzenia obliczeń oraz zapisu PDF, Word i Excel."),
            ) + CJK_ROOTS + WAVE4_ROOTS + (tuple(FRCA["root"][:2]) + (f"/fr-ca/{FRCA['slug']}/", FRCA["root"][2]),):
                value["locales"][tag] = {
                    "slug": "", "title": title, "description": title, "h1": title,
                    # 9 copies (the shortest wave-4 intro is ~24 words): check_site.py fails a root under MIN_WORDS (250) words in <main> (NIK-961, 8 Dec 2026).
                    "body_html": f'<p>{introduction}</p>' * 9 + f'<p><a href="{path}">{title}</a></p>',
                }
        page_file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    locales = load(data / "locales.json")
    for tag in ("de", "ar", "he", "pl", "fr-CA", *CJK_PAGES, *WAVE4_PAGES):
        locales[tag]["ui"] = locales["en"]["ui"]
    save(data / "locales.json", locales)
    en = load(data / "law/en-US.json")  # en-US keeps its real check record: the tests below prove that it opens the real pages.
    law = load(FIX / "de-DE.law.json")
    law["ui"] = {**copy.deepcopy(en["ui"]), **law.pop("ui_overrides")}
    save(data / "law/de-DE.json", law)
    # NIK-866 (6 Dec 2026): real SAR/ILS/PLN fmt blocks matching Chrome Intl for Arabic/Hebrew RTL and Polish Latin-Ext.
    ar = {**copy.deepcopy(en), "locale": "ar-SA", "country": "SA", "currency": "SAR", "dir": "rtl", "dateFmt": "D/M/Y", "page": [595, 842],
          "fmt": {"symbol": "ر.س.", "after": True, "thousands": "٬", "decimal": "٫", "digits": "arab"}}
    ar["ui"].update({"title_invoice": "فاتورة", "inv_no": "رقم الفاتورة", "bill_to": "الفاتورة إلى", "desc": "الوصف", "qty": "الكمية",
                     "unit": "الوحدة", "price": "السعر", "amount": "المبلغ", "labor_total": "أجور العمل", "parts_total": "المواد والقطع",
                     "parts_short": "المواد", "net": "المجموع الفرعي", "taxLine": "ضريبة القيمة المضافة", "gross": "الإجمالي",
                     "paid_line": "المدفوع", "balance_line": "الرصيد المستحق"})
    save(data / "law/ar-SA.json", ar)
    he = {**copy.deepcopy(en), "locale": "he-IL", "country": "IL", "currency": "ILS", "dir": "rtl", "dateFmt": "D/M/Y", "page": [595, 842],
          "fmt": {"symbol": "₪", "after": True, "thousands": ",", "decimal": "."}}
    he["ui"].update({"title_invoice": "חשבונית", "inv_no": "מספר חשבונית", "gross": "סה\"כ", "net": "סכום ביניים", "taxLine": "מע\"מ"})
    save(data / "law/he-IL.json", he)
    pl = {**copy.deepcopy(en), "locale": "pl-PL", "country": "PL", "currency": "PLN", "dir": "ltr", "dateFmt": "D.M.Y", "page": [595, 842],
          "fmt": {"symbol": "zł", "after": True, "thousands": " ", "decimal": ",", "group_min": 2}}
    pl["ui"].update({"title_invoice": "FAKTURA", "inv_no": "Nr faktury", "gross": "Razem", "net": "Netto", "taxLine": "VAT"})
    save(data / "law/pl-PL.json", pl)
    sources = load(data / "sources.json")
    sources["fx-de"] = {"name": "Fixture source", "short": "Fixture", "url": "https://www.gesetze-im-internet.de/ustg_1980/__14.html", "checked": "2026-11-09", "used_for": "test"}
    save(data / "sources.json", sources)
    check = load(data / "source-check.json")
    check["fx-de"] = {"status": "ok", "checked": "2026-11-09", "numbers": 0, "missing": []}
    save(data / "source-check.json", check)
    demand = load(data / "demand.json")
    demand["fixture demand row"] = {"volume": None, "source": "fixture"}
    save(data / "demand.json", demand)
    page = load(FIX / "de-plumbing.page.json")
    page["translation_group"] = SOME_PAGE
    save(data / "tool-pages/fixture-de.json", page)
    # The freelancer page may be blocked for its own data; these tests are about the fixture pages and SOME_PAGE.
    arabic = copy.deepcopy(page)
    arabic.update(id="fixture-ar", locale="ar", law="ar-SA", slug="fatura/sibaka", title="فاتورة السباكة", h1="نموذج فاتورة السباكة", description="صفحة اختبار لا تنشر.")
    # Own text, or gate 6 would block both fixture pages as near-duplicates of each other.
    def arabize(node, key=""):
        if isinstance(node, dict):
            return {k: arabize(v, k) if k in ("heading", "intro_html", "why_label", "rows", "items", "html", "title", "q", "a", "name", "line_items", "must_show", "rules", "faq", "lede_html") else v for k, v in node.items()}
        if isinstance(node, list):
            return [arabize(v, key) for v in node]
        arabize.n += 1
        return " ".join(f"نص{arabize.n}{i}" for i in range(8)) if isinstance(node, str) else node
    arabize.n = 0
    for part in ("must_show", "line_items", "rules", "faq"):
        arabic[part] = arabize(arabic[part])
    arabic["example"] = {**arabic["example"], "heading": "مثال", "intro_html": "فاتورة ثانية"}
    arabic["form"]["sample"].pop("mode", None)
    arabic["form"]["sample"].update(bizName="مؤسسة السباكة", custName="شركة السلام للسباكة", rate="15", taxOn="all", paid="",
                                    items=[{"d": "إصلاح تسرب الأنابيب الرئيسية", "q": 2, "u": "ساعة", "r": 90, "k": "L"}])
    arabic["example"]["items"] = [{"d": "صيانة السخان", "q": 1, "u": "وحدة", "r": 150, "k": "L"}]
    save(data / "tool-pages/fixture-ar.json", arabic)
    def make_script_fixture(tag: str, law_id: str, slug: str, title: str, h1: str, word_prefix: str, sample_patch: dict, ex_items: list[dict]) -> dict:
        out = copy.deepcopy(page)
        out.update(id=f"fixture-{tag}", locale=tag, law=law_id, slug=slug, title=title, h1=h1, description=title, crumb=title)
        cnt = [0]
        def fill_own(node, key=""):
            if isinstance(node, dict):
                return {k: fill_own(v, k) if k in ("heading", "intro_html", "why_label", "rows", "items", "html", "title", "q", "a", "name", "line_items", "must_show", "rules", "faq", "lede_html") else v for k, v in node.items()}
            if isinstance(node, list):
                return [fill_own(v, key) for v in node]
            cnt[0] += 1
            return " ".join(f"{word_prefix}{cnt[0]}{i}" for i in range(8)) if isinstance(node, str) else node
        for part in ("must_show", "line_items", "rules", "faq"):
            out[part] = fill_own(out[part])
        out["example"] = {**out["example"], "heading": f"{word_prefix}2", "intro_html": f"{word_prefix}3", "items": ex_items}
        out["form"]["sample"].pop("mode", None)
        out["form"]["sample"].update({"rate": "18", "taxOn": "all", "paid": "", **sample_patch})
        save(data / f"tool-pages/fixture-{tag}.json", out)
        return out
    hebrew = make_script_fixture("he", "he-IL", "hatsaat/instalatsia", "חשבונית אינסטלציה", "תבנית חשבונית אינסטלציה", "בדיקה",
                                 {"bizName": "אינסטלציה לדוגמה בע\"מ", "custName": "חברת שלום לבנייה", "items": [{"d": "החלפת ברז מטבח ובדיקת לחץ", "q": 1, "u": "עבודה", "r": 350, "k": "L"}]},
                                 [{"d": "פתיחת סתימה בכיור", "q": 1, "u": "שעה", "r": 180, "k": "L"}])
    polish = make_script_fixture("pl", "pl-PL", "kosztorys/hydraulik", "Faktura hydraulika", "Wzór faktury hydraulika", "próba",
                                 {"bizName": "Usługi Hydrauliczne Łódź", "custName": "Janusz Żółć-Ćwikliński", "rate": "23", "items": [{"d": "Wymiana baterii łazienkowej z montażem", "q": 1, "u": "usługa", "r": 250, "k": "L"}]},
                                 [{"d": "Udrażnianie odpływu kuchennego", "q": 1, "u": "usługa", "r": 180, "k": "L"}])
    cjk = []
    for tag, spec in [*CJK_PAGES.items(), ("fr-CA", FRCA)]:
        record = load(FIX / f"{spec['law']}.law.json")
        record.pop("_note")
        record["ui"] = {**copy.deepcopy(en["ui"]), **record.pop("ui_overrides")}
        save(data / f"law/{spec['law']}.json", record)
        cjk.append((spec["law"], cjk_page(page, tag, spec)))
        save(data / f"tool-pages/fixture-{tag}.json", cjk[-1][1])
    for tag, spec in WAVE4_PAGES.items():
        ld = copy.deepcopy(spec["law_def"])
        record = {
            "locale": ld["locale"], "country": ld["country"], "dir": "ltr", "page": [595, 842],
            "tax": {"type": "rate"}, "notes": [], "paper_size": "A4",
            "official_urls": ["https://www.gesetze-im-internet.de/ustg_1980/__14.html"],
            "e_invoice": {"status": "fixture", "as_of": TODAY, "source": "https://www.gesetze-im-internet.de/ustg_1980/__14.html"},
            "exemption_text": None, "reverse_charge": None,
            "currency": ld["currency"], "dateFmt": ld["dateFmt"], "fmt": ld["fmt"],
            "tax_name": ld["tax_name"], "tax_rate": spec["pool"], "required_fields": spec["pool"], "retention": spec["pool"],
            "ui": {**copy.deepcopy(en["ui"]), **ld["ui_overrides"]},
        }
        save(data / f"law/{spec['law']}.json", record)
        cjk.append((spec["law"], cjk_page(page, tag, spec)))
        save(data / f"tool-pages/fixture-{tag}.json", cjk[-1][1])
    # Throwaway records use each law currency, matching the claims checked at the real build boundary.
    # The failures of gate 5 are tested on en-US.
    for law_id, fixture in (("de-DE", page), ("ar-SA", arabic), ("he-IL", hebrew), ("pl-PL", polish), *cjk):
        record = load(data / f"law/{law_id}.json")
        rows = fact_review.law_statements(record) + fact_review.page_statements(fixture, sources, record["currency"])
        save(data / f"law/{law_id}.review.json", {"statements": {r["id"]: fixture_row(sources[fixture["source_ids"][0]]["url"], r["claim"]) for r in rows}})
    return data


CJK_PAGES = load(FIX / "cjk.pages.json")["pages"]
WAVE4_PAGES = load(FIX / "wave4.pages.json")["pages"]
FRCA = load(FIX / "fr-CA.page.json")  # 5 Dec 2026: a tax rate typed "14,975" must print "14,975%" on the server paper and the live paper.
WAVE4_ROOTS = tuple((tag, spec["root"][0], f"/{tag.lower()}/{spec['slug']}/", spec["root"][1]) for tag, spec in WAVE4_PAGES.items())
# Native roots, so the fixture breadcrumbs have real sitemap roots (as de/ar above). Each says what the test page is for.
ROOT_TITLES = {"ja": "請求書テストのトップ", "ko": "청구서 테스트 첫 화면", "zh-Hans": "收款单测试首页", "zh-Hant": "請款單測試首頁"}
CJK_ROOTS = tuple((tag, ROOT_TITLES[tag], f"/{tag.lower()}/{spec['slug']}/", text) for (tag, spec), text in zip(CJK_PAGES.items(), (
    "このページは請求書フォームの動作確認のためのテスト用トップページです。水道工事の見本を開き、作業内容とお客様の情報を入力して、"
    "プレビューで明細と金額を確かめてください。見本の名前と金額は計算の確認用で、実在の会社や料金の目安ではありません。"
    "内容を確認したら、書類をPDF、Word、Excelのいずれかの形式で保存できます。"
    "入力した内容はブラウザーの中だけで扱われ、テストが終わると消えます。このページは公開されません。",
    "이 페이지는 청구서 양식을 확인하기 위한 테스트용 첫 화면입니다. 설비 공사 예시를 열고 작업 내용과 고객 정보를 입력한 뒤 "
    "미리 보기에서 품목과 금액을 확인하십시오. 예시의 이름과 금액은 계산 확인용이며 실제 회사나 요금 기준이 아닙니다. "
    "내용을 확인한 후 문서를 PDF, Word 또는 Excel 형식으로 저장할 수 있습니다.",
    "本页面是用于检查收款单表格的测试首页。请打开水电维修示例，填写施工内容和客户信息，然后在预览中核对各项明细和金额。"
    "示例中的名称和金额仅用于检查计算，不代表真实公司或收费标准。核对完成后，可以将文件保存为PDF、Word或Excel格式。"
    "这些内容只在测试中使用，不会发布到网站上。"
    "输入的数据只在浏览器中处理，测试结束后就会清除。每一行的数量、单价和金额都可以随时修改，预览会立即更新。",
    "本頁面是用來檢查請款單表格的測試首頁。請開啟水電維修範例，填寫施工內容與客戶資料，然後在預覽中核對各項明細與金額。"
    "範例中的名稱與金額僅供檢查計算，並不代表真實公司或收費標準。核對完成後，可以將文件儲存為PDF、Word或Excel格式。"
    "這些內容只在測試中使用，不會發布到網站上。"
    "輸入的資料只在瀏覽器中處理，測試結束後就會清除。每一行的數量、單價與金額都可以隨時修改，預覽會立即更新。")))


def cjk_page(german: dict, tag: str, spec: dict) -> dict:
    """A CJK page from the German fixture: native sample, native filled job, and own text in every block (gate 6)."""
    out = copy.deepcopy(german)
    out.update(id=f"fixture-{tag}", locale=tag, law=spec["law"], slug=spec["slug"], title=spec["title"], h1=spec["h1"], crumb=spec["crumb"],
               link_text=spec["crumb"], description=spec["title"], lede_html=spec["title"] + "。" + spec["pool"])
    n = [0]
    def own(node, key=""):
        if isinstance(node, dict):
            return {k: own(v, k) if k in ("heading", "intro_html", "why_label", "rows", "items", "html", "title", "q", "a", "name", "faq_heading") else v for k, v in node.items()}
        if isinstance(node, list):
            return [own(v, key) for v in node]
        n[0] += 1
        return " ".join(f"{spec['pool']}{n[0]}{i}" for i in range(8)) if isinstance(node, str) else node
    for part in ("must_show", "line_items", "rules", "faq"):
        out[part] = own(out[part])
    out["faq_heading"] = spec["pool"][:4]
    out["example"] = {**out["example"], "heading": spec["crumb"] + spec["pool"][:2], "intro_html": spec["pool"], "items": spec["example"]}
    sample = {**out["form"]["sample"], **spec["sample"], "mode": "", "rate": spec.get("rate", "10"), "taxOn": "all", "paid": ""}
    sample.pop("kind", None)
    out["form"] = {**out["form"], "sample": sample}
    if spec.get("kind") == "estimate":
        out["type"] = "trade_estimate"
        out["form"]["kind"] = "estimate"
    return out


def build(data: Path, out: Path) -> subprocess.CompletedProcess:
    return run(str(ROOT / "build.py"), "--data", str(data), "--out", str(out), "--today", TODAY)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve(folder: Path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def blocked(out: Path, data_edit_path: str) -> tuple[bool, bool]:
    raw = (out / data_edit_path.strip("/") / "index.html").read_text(encoding="utf-8")
    listed = any(data_edit_path in f.read_text(encoding="utf-8") for f in out.glob("sitemap-*.xml"))
    return 'content="noindex"' in raw, listed


def check_merge() -> None:
    """The record cannot lie about a quote or a date: review_checks.merge runs on a copy of the data with planted results."""
    import review_checks as rc
    with tempfile.TemporaryDirectory(dir=Path.home() / ".cache") as tmp_name:
        tmp = Path(tmp_name)
        shutil.copytree(ROOT / "data", tmp / "data")
        kept = rc.ROOT, rc.CACHE
        rc.ROOT, rc.CACHE = tmp, tmp / "cache"
        try:
            sources, seen, _ = rc.load()
            st = next(s for s in seen.values() if s["kind"] == "rule" and s.get("source_id") != rc.ADVICE and not s.get("extra_source_ids"))
            key = st.get("source_id") or next(k for k, s in sources.items() if s["url"] == st["source_url"])
            (rc.CACHE / "src").mkdir(parents=True)
            (rc.CACHE / "src" / f"{key}.txt").write_text("The real text of the source.", "utf-8")
            old = datetime.datetime(2026, 1, 15).timestamp()
            for checker, quote in [("a", "The real text of the source."), ("b", "A quote that the source does not hold.")]:
                folder = rc.CACHE / "results" / checker
                folder.mkdir(parents=True)
                result = folder / f"{key}.json"
                result.write_text(json.dumps([{"id": st["id"], "verdict": "confirmed", "quote": quote}]), "utf-8")
                os.utime(result, (old, old))
            with contextlib.redirect_stdout(io.StringIO()):
                rc.merge()
            checks = {c["checker"]: c for c in load(tmp / "data/law/en-US.review.json")["statements"][st["id"]]["checks"]}
            expect("merge: a real quote stays confirmed", checks["a"]["verdict"] == "confirmed", str(checks["a"]))
            expect("merge: a quote that is not in the source fails", checks["b"]["verdict"] == "not_found", str(checks["b"]))
            expect("merge: a re-merge keeps the date of the run", checks["a"]["date"] == "2026-01-15", str(checks["a"]))
            expect("merge: a range quote needs both numbers", not rc.quote_ok("from $40 per hour", rc.norm_q("from $40 per hour to $90"), "Labor: $40-$90", "range") and rc.quote_ok("$40 to $90", rc.norm_q("from $40 to $90"), "Labor: $40-$90", "range"), "")
        finally:
            rc.ROOT, rc.CACHE = kept


def pdf_fonts(path: Path) -> str:
    return subprocess.run(["pdffonts", str(path)], capture_output=True, text=True, timeout=60, check=True).stdout


def font_failures(browser, base: str, ja: str, ja_law: dict, tmp: Path, download) -> None:
    """A font that cannot be used: the PDF still downloads (Helvetica, "?"), and the form names the lost letters.
    Review round 1 (5 Dec 2026): a 200 answer with an HTML body and a fetch that never answers (12 s abort) are failures too."""
    def stall(route):  # never answers: only the abort in tool.js can end this fetch
        pass
    for name, handler in (("404", lambda route: route.fulfill(status=404, body="gone")),
                          ("200 with an HTML body", lambda route: route.fulfill(status=200, body="<html><body>Please wait</body></html>", content_type="text/html")),
                          ("a stalled fetch", stall)):
        ctx = browser.new_context(accept_downloads=True)
        ctx.route("**/assets/fonts/**", handler)
        pg = ctx.new_page()
        pg.goto(base + ja)
        pg.wait_for_function("window.__invoice!==undefined")
        try:
            broken = download(pg, tmp / "no-font.pdf")
        except Exception as err:
            expect(f"3b font {name}: the PDF still downloads within 20 s", False, str(err)[:200])
            ctx.close()
            continue
        text = gate_browser.pdf_text(broken)
        expect(f"3b font {name}: the PDF still opens and holds the Latin text", "T1234567890123" in text and "CID" not in pdf_fonts(broken), text[:200])
        missing = pg.inner_text("#missing")
        expect(f"3b font {name}: the form warns about the lost letters", ja_law["ui"]["pdf_lost"].split("{chars}")[0] in missing and "請" in missing, missing)
        ctx.close()


def cjk_proof(base: str, data: Path, paths: dict[str, str]) -> None:
    """3b: real Chrome, real downloads, real pdftotext and pdffonts. Set CJK_PROOF_DIR to keep the PDFs (sizes print either way)."""
    from playwright.sync_api import sync_playwright
    keep = Path(os.environ["CJK_PROOF_DIR"]) if os.environ.get("CJK_PROOF_DIR") else None
    if keep:
        keep.mkdir(parents=True, exist_ok=True)
    font_id = {"ja": "JP", "ko": "KR", "zh-Hans": "SC", "zh-Hant": "TC"}

    def download(pg, out: Path) -> Path:
        with pg.expect_download(timeout=20000) as info:
            pg.click("#dl-pdf")
        info.value.save_as(out)
        if keep:
            shutil.copy(out, keep / out.name)
        return out

    with sync_playwright() as pw, tempfile.TemporaryDirectory(dir=Path.home() / ".cache", prefix="invoicesnap-cjk-") as t:
        tmp = Path(t)
        browser = pw.chromium.launch(headless=True, channel="chrome")
        for tag, path in paths.items():
            spec, law = CJK_PAGES[tag], load(data / f"law/{CJK_PAGES[tag]['law']}.json")
            ctx = browser.new_context(accept_downloads=True)
            pg, fonts = ctx.new_page(), []
            pg.on("request", lambda r, fonts=fonts: fonts.append(r.url) if "/assets/fonts/" in r.url else None)
            pg.goto(base + path)
            pg.wait_for_function("window.__invoice!==undefined")
            expect(f"3b {tag}: no font is fetched before an edit or a download", fonts == [], fonts)
            sample = download(pg, tmp / f"sample-{tag}.pdf")
            text, info = gate_browser.pdf_text(sample), pdf_fonts(sample)
            native = [spec["sample"]["custName"], spec["sample"]["bizName"]] + [i["d"] for i in spec["sample"]["items"]] + ([law["ui"]["title_estimate"]] if spec.get("kind") == "estimate" else [law["ui"]["title_invoice"], law["ui"]["gross"]])
            expect(f"3b {tag}: pdftotext finds the native customer, lines and labels", all(n in text for n in native), [n for n in native if n not in text])
            lost = sorted({c for n in native for c in n if not c.isspace() and c not in text})
            expect(f"3b {tag}: zero lost glyphs", not lost and "?" not in text, lost)
            total = pg.evaluate("window.__invoice.totals().gross")
            expect(f"3b {tag}: pdftotext finds the total", gate_browser.has_amount(text, total, law), (total, text[-300:]))
            expect(f"3b {tag}: pdffonts shows an embedded subset CID font", re.search(r"[A-Z]{6}\+NotoSans" + font_id[tag] + r"-PDF\s+CID TrueType\s+Identity-H\s+yes yes yes", info) is not None, info)
            expect(f"3b {tag}: only its own font file was fetched", fonts == [f"{base}/assets/fonts/NotoSans{font_id[tag]}-PDF.ttf"], fonts)
            size = sample.stat().st_size
            print(f"     3b {tag}: sample PDF {size:,} bytes", flush=True)
            expect(f"3b {tag}: the PDF stays under 300 KB", size < 300_000, size)
            # Typed native text, after the edit has already fetched the font.
            pg.click("#clear")
            pg.fill('[data-f="custName"]', spec["typed"]["custName"])
            row = pg.locator("#items .row").first
            row.locator('[data-i="d"]').fill(spec["typed"]["line"])
            row.locator('[data-i="q"]').fill("2")
            row.locator('[data-i="r"]').fill("1250")
            warning = law["ui"]["pdf_lost"].split("{chars}")[0]
            pg.wait_for_timeout(300)
            expect(f"3b {tag}: no lost-letter warning for letters the font has", warning not in pg.inner_text("#missing"), pg.inner_text("#missing"))
            typed = gate_browser.pdf_text(download(pg, tmp / f"typed-{tag}.pdf"))
            expect(f"3b {tag}: typed native text reaches the PDF", spec["typed"]["custName"] in typed and spec["typed"]["line"] in typed, typed[:300])
            expect(f"3b {tag}: typed total 2 x 1250", gate_browser.has_amount(typed, 2500, law), typed[-300:])
            ctx.close()
        ja_law, ja = load(data / "law/ja-JP.json"), paths["ja"]
        # A Korean name on a Japanese page: the Korean font joins the Japanese one.
        ctx = browser.new_context(accept_downloads=True)
        pg = ctx.new_page()
        pg.goto(base + ja)
        pg.wait_for_function("window.__invoice!==undefined")
        pg.fill('[data-f="custName"]', "김민준 様")
        mixed = download(pg, tmp / "mixed-ja-ko.pdf")
        expect("3b a Korean name on a Japanese page reaches the PDF", "김민준 様" in gate_browser.pdf_text(mixed), gate_browser.pdf_text(mixed)[:200])
        expect("3b the mixed PDF embeds both fonts", "NotoSansJP-PDF" in pdf_fonts(mixed) and "NotoSansKR-PDF" in pdf_fonts(mixed), pdf_fonts(mixed))
        ctx.close()
        font_failures(browser, base, ja, ja_law, tmp, download)
        # A Latin-1 page: no font request, even after an edit and a download; the PDF stays Helvetica only.
        ctx = browser.new_context(accept_downloads=True)
        pg, fonts = ctx.new_page(), []
        pg.on("request", lambda r: fonts.append(r.url) if "/assets/fonts/" in r.url else None)
        pg.goto(base + SOME_PATH)
        pg.wait_for_function("window.__invoice!==undefined")
        pg.fill('[data-f="custName"]', "Café Müller – Ørsted & Søn")
        latin = download(pg, tmp / "latin.pdf")
        expect("3b a Latin-1 page fetches no font", fonts == [], fonts)
        expect("3b a Latin-1 PDF is Helvetica only", "CID" not in pdf_fonts(latin) and "Café Müller – Ørsted & Søn" in gate_browser.pdf_text(latin), pdf_fonts(latin))
        ctx.close()
        browser.close()


def hb_failures(browser, base: str, hi: str, hi_law: dict, th: str, th_law: dict, tmp: Path, download) -> None:
    """When hb.wasm fails (404, 200 HTML, or stalled fetch), shaped scripts degrade gracefully without breaking download."""
    def stall(route):
        pass
    cases = [
        ("hi", hi, hi_law, "HI-2026-0147", "प", "404", lambda route: route.fulfill(status=404, body="gone")),
        ("th", th, th_law, "TH-2026-0147", "ใ", "200 with HTML", lambda route: route.fulfill(status=200, body="<html><body>wait</body></html>", content_type="text/html")),
        ("th", th, th_law, "TH-2026-0147", "ใ", "stalled fetch", stall),
    ]
    for tag, path, law, marker, lost_char, name, handler in cases:
        ctx = browser.new_context(accept_downloads=True)
        ctx.route("**/assets/fonts/hb.wasm", handler)
        pg, errors, fonts = ctx.new_page(), [], []
        pg.on("pageerror", lambda err, errors=errors: errors.append(str(err)))
        pg.on("request", lambda r, fonts=fonts: fonts.append(r.url) if "/assets/fonts/" in r.url else None)
        pg.goto(base + path)
        pg.wait_for_function("window.__invoice!==undefined")
        try:
            broken = download(pg, tmp / f"no-hb-{tag}.pdf")
        except Exception as err:
            expect(f"3c hb.wasm {name} ({tag}): PDF still downloads within 20 s", False, str(err)[:200])
            ctx.close()
            continue
        text = gate_browser.pdf_text(broken)
        expect(f"3c hb.wasm {name} ({tag}): PDF opens with Latin text and no JS error", marker in text and not errors, (errors, text[:200]))
        cjk = [u for u in fonts if any(f"NotoSans{k}-PDF" in u for k in ("JP", "KR", "SC", "TC"))]
        expect(f"3c hb.wasm {name} ({tag}): never cascades to CJK fonts", not cjk, fonts)
        if tag == "th":
            expect(f"3c hb.wasm {name} ({tag}): falls back to Helvetica", "CID" not in pdf_fonts(broken), pdf_fonts(broken))
        else:
            expect(f"3c hb.wasm {name} ({tag}): embeds at most LGC for ₹", all(k not in pdf_fonts(broken) for k in ("JP", "KR", "SC", "TC", "Deva")), pdf_fonts(broken))
        missing = pg.inner_text("#missing")
        expect(f"3c hb.wasm {name} ({tag}): form warns about lost letters", law["ui"]["pdf_lost"].split("{chars}")[0] in missing and lost_char in missing, missing)
        ctx.close()


def wave4_proof(base: str, data: Path, paths: dict[str, str]) -> None:
    """3c (NIK-867): Devanagari, Thai, Greek, Cyrillic (ru/uk), Vietnamese, Latin-Ext (sk/hr), hb.wasm lazy-load and fallback."""
    from playwright.sync_api import sync_playwright
    keep = Path(os.environ["WAVE4_PROOF_DIR"]) if os.environ.get("WAVE4_PROOF_DIR") else None
    if keep:
        keep.mkdir(parents=True, exist_ok=True)

    def download(pg, out: Path) -> Path:
        with pg.expect_download(timeout=20000) as info:
            pg.click("#dl-pdf")
        info.value.save_as(out)
        if keep:
            shutil.copy(out, keep / out.name)
        return out

    with sync_playwright() as pw, tempfile.TemporaryDirectory(dir=Path.home() / ".cache", prefix="invoicesnap-w4-") as t:
        tmp = Path(t)
        browser = pw.chromium.launch(headless=True, channel="chrome")
        for tag, path in paths.items():
            spec, law = WAVE4_PAGES[tag], load(data / f"law/{WAVE4_PAGES[tag]['law']}.json")
            ctx = browser.new_context(accept_downloads=True)
            pg, fonts = ctx.new_page(), []
            pg.on("request", lambda r, fonts=fonts: fonts.append(r.url) if "/assets/fonts/" in r.url else None)
            pg.goto(base + path)
            pg.wait_for_function("window.__invoice!==undefined")
            expect(f"3c {tag}: no font or wasm fetched before edit or download", fonts == [], fonts)
            sample = download(pg, tmp / f"sample-{tag}.pdf")
            text, info = gate_browser.pdf_text(sample), pdf_fonts(sample)
            compact = "".join(text.split())
            left_col = "".join("".join(re.split(r" {2,}", ln.strip())[0].split()) for ln in text.splitlines() if ln.strip())
            native = [spec["sample"]["custName"], spec["sample"]["bizName"], law["ui"]["title_invoice"], law["ui"]["gross"]] + [i["d"] for i in spec["sample"]["items"]]
            expect(f"3c {tag}: pdftotext finds native customer, lines and labels", all("".join(n.split()) in compact or "".join(n.split()) in left_col for n in native), [n for n in native if "".join(n.split()) not in compact and "".join(n.split()) not in left_col])
            lost = sorted({c for n in native for c in n if not c.isspace() and c not in text})
            expect(f"3c {tag}: zero lost code points (including combining marks)", not lost and "?" not in text, lost)
            total = pg.evaluate("window.__invoice.totals().gross")
            expect(f"3c {tag}: pdftotext finds the total", gate_browser.has_money(text, total, law), (total, text[-300:]))
            if tag == "hi":
                expect("3c hi: Indian lakhs/crores grouping ₹12,34,567.89 in sample PDF", "₹12,34,567.89" in text, text[-400:])
            if tag == "th":
                bad_starts = [ln for ln in text.splitlines() if re.match(r"^\s*[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]", ln)]
                expect("3c th: wrapped Thai lines never start with a combining mark", not bad_starts, bad_starts)
            expect(f"3c {tag}: pdffonts shows embedded subset {spec['font']}", re.search(r"[A-Z]{6}\+" + re.escape(spec["font"]) + r"\s+CID TrueType\s+Identity-H\s+yes yes yes", info) is not None, info)
            want_urls = {f"{base}/assets/fonts/{spec['font']}.ttf"} | ({f"{base}/assets/fonts/hb.wasm"} if spec["shape"] else set())
            expect(f"3c {tag}: exact font/wasm fetch set (hb.wasm only for hi/th)", set(fonts) == want_urls and len(fonts) == len(want_urls), fonts)
            size = sample.stat().st_size
            print(f"     3c {tag}: sample PDF {size:,} bytes", flush=True)
            expect(f"3c {tag}: sample PDF stays under 300 KB", size < 300_000, size)
            pg.click("#clear")
            pg.fill('[data-f="custName"]', spec["typed"]["custName"])
            row = pg.locator("#items .row").first
            row.locator('[data-i="d"]').fill(spec["typed"]["line"])
            if tag == "hi":
                pg.fill('[data-f="rate"]', "0")
                row.locator('[data-i="q"]').fill("1")
                row.locator('[data-i="r"]').fill(spec["typed"]["price"])
                pg.fill('[data-f="terms"]', "constructor toString __proto__")
                want_total = 1234567.89
            elif tag == "hr":
                row.locator('[data-i="q"]').fill("2")
                row.locator('[data-i="r"]').fill("1250")
                pg.fill('[data-f="paid"]', "3000")
                want_total = 2500
            else:
                row.locator('[data-i="q"]').fill("2")
                row.locator('[data-i="r"]').fill("1250")
                want_total = 2500
            warning = law["ui"]["pdf_lost"].split("{chars}")[0]
            pg.wait_for_timeout(300)
            expect(f"3c {tag}: no lost-letter warning for typed native text", warning not in pg.inner_text("#missing"), pg.inner_text("#missing"))
            typed = gate_browser.pdf_text(download(pg, tmp / f"typed-{tag}.pdf"))
            typed_compact = "".join(typed.split())
            typed_left = "".join("".join(re.split(r" {2,}", ln.strip())[0].split()) for ln in typed.splitlines() if ln.strip())
            line_flat = "".join(spec["typed"]["line"].split())
            expect(f"3c {tag}: typed native text reaches PDF", spec["typed"]["custName"] in typed and (line_flat in typed_compact or line_flat in typed_left), typed[:400])
            expect(f"3c {tag}: typed total reaches PDF", gate_browser.has_money(typed, want_total, law), typed[-300:])
            if tag == "hi":
                expect("3c hi: Object.prototype keys render without breaking shaping", "constructor toString __proto__" in typed and "?" not in typed, typed[-300:])
            if tag == "hr":
                expect("3c hr: negative balance normalizes U+2212 without '?'", "?" not in typed and "-500,00" in typed, typed[-300:])
            if tag == "th":
                bad_starts = [ln for ln in typed.splitlines() if re.match(r"^\s*[\u0E31\u0E34-\u0E3A\u0E47-\u0E4E]", ln)]
                wrapped = spec["typed"]["line"] not in typed and line_flat in typed_left
                expect("3c th: typed long spaceless Thai wraps across lines without splitting marks", wrapped and not bad_starts, (wrapped, bad_starts))
            ctx.close()
        hb_failures(browser, base, paths["hi"], load(data / "law/hi-IN.json"), paths["th"], load(data / "law/th-TH.json"), tmp, download)
        browser.close()


def main() -> int:
    check_merge()
    with tempfile.TemporaryDirectory(dir=Path.home() / ".cache", prefix="invoicesnap-test-") as t:
        tmp = Path(t)
        data, out = make_data(tmp), tmp / "dist"
        res = build(data, out)
        expect("fixture builds", res.returncode == 0, res.stderr)
        de_path, ar_path, he_path, pl_path = "/de/rechnung-vorlage/sanitaer/", "/ar/fatura/sibaka/", "/he/hatsaat/instalatsia/", "/pl/kosztorys/hydraulik/"
        noindex, listed = blocked(out, de_path)
        expect("1 German page is live and in the sitemap", not noindex and listed, res.stderr[-600:])
        en_html = (out / SOME_PATH.strip("/") / "index.html").read_text(encoding="utf-8")
        de_html = (out / de_path.strip("/") / "index.html").read_text(encoding="utf-8")
        for raw in (en_html, de_html):
            expect("translation cluster has reciprocal en/de and English x-default",
                   f'hreflang="de" href="https://invoicesnap.work{de_path}"' in raw and
                   f'hreflang="en" href="https://invoicesnap.work{SOME_PATH}"' in raw and
                   f'hreflang="x-default" href="https://invoicesnap.work{SOME_PATH}"' in raw)
        expect("language switcher marks the current locale", 'hreflang="de" href="https://invoicesnap.work' + de_path + '" aria-current="page"' in de_html)

        server, base = serve(out)
        cjk_paths = {tag: f"/{tag.lower()}/{spec['slug']}/" for tag, spec in CJK_PAGES.items()}
        wave4_paths = {tag: f"/{tag.lower()}/{spec['slug']}/" for tag, spec in WAVE4_PAGES.items()}
        frca_path = f"/fr-ca/{FRCA['slug']}/"
        results = gate_browser.run(base, [de_path, ar_path, he_path, pl_path, SOME_PATH, frca_path, *cjk_paths.values(), *wave4_paths.values()])
        expect("fr-CA page with tax rate 14,975 passes the browser gate (server paper = live paper)", results[frca_path] == [], results[frca_path])
        frca_html = (out / frca_path.strip("/") / "index.html").read_text(encoding="utf-8")
        expect("fr-CA server paper prints the rate with a decimal comma", "Taxes 14,975%" in frca_html, re.findall(r"Taxes[^<]{0,20}", frca_html))
        for tag, path in cjk_paths.items():
            expect(f"3b {tag} page passes the browser gate on an embedded font", results[path] == [], results[path])
        cjk_proof(base, data, cjk_paths)
        for tag, path in wave4_paths.items():
            expect(f"3c {tag} page passes the browser gate on an embedded font", results[path] == [], results[path])
        wave4_proof(base, data, wave4_paths)
        expect("1 German page passes the browser gate", results[de_path] == [], results[de_path])
        raw = (out / de_path.strip("/") / "index.html").read_text(encoding="utf-8")
        expect("1 German page carries the record: tax modes and A4", "§ 13b UStG" in raw and "595" in raw and "EUR" in raw, "")
        expect("3 Arabic RTL page passes the browser gate (shaping, Lam-Alef, Arabic-Indic digits)", results[ar_path] == [], results[ar_path])
        expect("3 Hebrew RTL page passes the browser gate (RTL bidi + ILS)", results[he_path] == [], results[he_path])
        expect("3 Polish Latin-Extended page passes the browser gate (NotoSansLatinExt)", results[pl_path] == [], results[pl_path])
        raw = (out / ar_path.strip("/") / "index.html").read_text(encoding="utf-8")
        expect('3 Arabic page has dir="rtl"', 'lang="ar" dir="rtl"' in raw, raw[:200])
        raw_he = (out / he_path.strip("/") / "index.html").read_text(encoding="utf-8")
        expect('3 Hebrew page has dir="rtl"', 'lang="he" dir="rtl"' in raw_he, raw_he[:200])
        expect("control: an English page passes the browser gate", results[SOME_PATH] == [], results[SOME_PATH])
        check = run(str(ROOT / "check_site.py"), "--dir", str(out), "--data", str(data), "--no-browser")
        expect("control: check_site passes without browser", check.returncode == 0, check.stdout[-900:])

        # 2 and 4: each data gate can fail; the failed page gets noindex and leaves the sitemap.
        def bad(name: str, reason: str, file: str, edit, path: str = SOME_PATH) -> None:
            target = data / file
            before = target.read_text(encoding="utf-8")
            value = json.loads(before)
            edit(value)
            save(target, value)
            res = build(data, tmp / "bad")
            target.write_text(before, encoding="utf-8")
            if res.returncode != 0:  # "no build" is the other allowed outcome of a failed gate.
                expect(f"build stops: {name}", reason in res.stderr, res.stderr[-400:])
                return
            noindex, listed = blocked(tmp / "bad", path)
            expect(f"gate fails: {name}", reason in res.stderr and noindex and not listed, f"noindex={noindex} listed={listed}; {res.stderr[-500:]}")

        page = f"tool-pages/{SOME_PAGE}.json"
        items = lambda v: v["line_items"]["items"]  # noqa: E731
        # Gate 5 on the real record (Nikita's order, 9 Nov 2026). Control first: if the real record did not open the real pages, these prove nothing.
        noindex, listed = blocked(out, SOME_PATH)
        expect("5 real en-US page is live on the real record", not noindex and listed, f"noindex={noindex} listed={listed}; {res.stderr[-500:]}")
        review = data / "law/en-US.review.json"
        kept = review.read_text(encoding="utf-8")
        review.unlink()
        res = build(data, tmp / "bad")
        review.write_text(kept, encoding="utf-8")
        noindex, listed = blocked(tmp / "bad", SOME_PATH)
        expect("5 gate fails: no check record", "has no check record" in res.stderr and noindex and not listed, f"noindex={noindex} listed={listed}; {res.stderr[-500:]}")
        record_de = data / "law/de-DE.review.json"
        kept_de = record_de.read_text(encoding="utf-8")
        record_de.unlink()
        res = build(data, tmp / "bad")
        record_de.write_text(kept_de, encoding="utf-8")
        noindex, listed = blocked(tmp / "bad", de_path)
        expect("5 gate fails: no check record on another locale", "law record de-DE has no check record" in res.stderr and noindex and not listed, res.stderr[-500:])
        live_en = (tmp / "bad" / SOME_PATH.strip("/") / "index.html").read_text(encoding="utf-8")
        expect("blocked translation leaves the live alternate cluster", f'hreflang="de" href="https://invoicesnap.work{de_path}"' not in live_en)

        sources_now = load(data / "sources.json")
        plumbing = load(data / "tool-pages" / f"{SOME_PAGE}.json")
        rule_id = next(s["id"] for s in fact_review.page_statements(plumbing, sources_now) if s["kind"] == "rule")
        range_id = next(s["id"] for s in fact_review.page_statements(plumbing, sources_now) if s["kind"] == "range")
        law_id = next(s["id"] for s in fact_review.law_statements(load(data / "law/en-US.json")) if s["place"] == "retention")
        rec = "law/en-US.review.json"
        same = {"checker": "one-model", "verdict": "confirmed", "date": TODAY}
        bad("a fact is unchecked", f"gate 5: not checked: {rule_id}", rec, lambda v: v["statements"].pop(rule_id))
        bad("a range is unchecked", f"gate 5: not checked: {range_id}", rec, lambda v: v["statements"].pop(range_id))
        bad("a law record fact is unchecked", f"gate 5: not checked: {law_id}", rec, lambda v: v["statements"].pop(law_id))
        bad("a fact has one check", "1 different checkers agree, need 2", rec, lambda v: v["statements"][rule_id].update(checks=[same]))
        bad("two checks by the same model", "1 different checkers agree, need 2", rec, lambda v: v["statements"][rule_id].update(checks=[same, same]))
        bad("the checks disagree", "1 different checkers agree, need 2", rec, lambda v: v["statements"][rule_id].update(checks=[same, {**same, "checker": "two", "verdict": "not_found"}]))
        bad("a checker refuted the fact", "a checker refuted it", rec, lambda v: v["statements"][rule_id]["checks"].append({**same, "checker": "three", "verdict": "refuted"}))
        bad("a fact has no source", "no source URL", rec, lambda v: v["statements"][rule_id].pop("source_url"))
        bad("a check is too old", "days old, limit 365", rec, lambda v: [c.update(date="2020-01-01") for c in v["statements"][rule_id]["checks"]])
        bad("a rule marked as advice", "is always a fact", rec, lambda v: v["statements"][rule_id].update(type="advice"))
        bad("a range marked as advice", "is always a fact", rec, lambda v: v["statements"][range_id].update(type="advice"))
        bad("checks with no checker name", "0 different checkers agree, need 2", rec, lambda v: [c.pop("checker") for c in v["statements"][rule_id]["checks"]])
        bad("a confirmed check with no quote", "has no quote from the source", rec, lambda v: v["statements"][rule_id]["checks"][0].update(quote=""))
        bad("two agree and a third does not find it", "a checker disagrees", rec, lambda v: v["statements"][rule_id]["checks"].append({**same, "checker": "three", "verdict": "not_found"}))
        bad("the source was fetched too long ago", "the fetched source is", rec, lambda v: v["statements"][rule_id].update(source_fetched="2020-01-01"))
        bad("the record holds other text under the id", "the text changed after the check", rec, lambda v: v["statements"][range_id].update(claim="other text"))
        bad("a legal claim in the description", "gate 5: not checked: prose-", page, lambda v: v.update(description="Ohio law requires a license on each invoice, and this page explains it."))
        bad("a legal claim in the h1", "gate 5: not checked: prose-", page, lambda v: v.update(h1="Ohio law requires this invoice form"))
        bad("a legal claim with no legal word", "gate 5: not checked: prose-", page, lambda v: v.update(lede_html="You can deduct all mileage on your return."))
        bad("a claim in a heading", "gate 5: not checked: prose-", page, lambda v: v["must_show"].update(heading="Ohio requires a 5% fee on these"))
        bad("a claim in a sample field", "gate 5: not checked: prose-", page, lambda v: v["form"]["sample"].update(bizId="Ohio requires no license under $1,000"))
        bad("a record row with no text", "the text changed after the check", rec, lambda v: v["statements"][range_id].pop("claim"))
        cited_source = plumbing["source_ids"][0]
        bad("a claim in a source short name", "gate 5: not checked: prose-", "sources.json", lambda v: v[cited_source].update(short="Ohio law lets you deduct all mileage"))
        bad("a claim in a unit", "gate 5: not checked: prose-", page, lambda v: v["form"]["sample"]["items"][0].update(u="Ohio law lets you deduct it"))
        bad("a claim in a source date", "gate 5: not checked: prose-", "sources.json", lambda v: v[cited_source].update(page_date="Ohio law lets you deduct all mileage"))
        bad("a claim in a unit with other spaces", "gate 5: not checked: prose-", page, lambda v: v["form"]["sample"]["items"][0].update(u="Ohio\u00a0law\u00a0lets\u00a0you\u00a0deduct\u00a0it"))
        def plant_in_nested_form_word(v):
            group = next(g for g in v["ui"].values() if isinstance(g, dict) and any(isinstance(x, str) for x in g.values()))
            group[next(k for k, x in group.items() if isinstance(x, str))] = "Ohio law requires each of these"
        bad("a claim in a nested form word", "gate 5: not checked: prose-", "law/en-US.json", plant_in_nested_form_word)
        bad("a claim in the form words", "gate 5: not checked: prose-", "law/en-US.json", lambda v: v["ui"].update(missing="Ohio law requires each of these"))
        bad("a legal claim in the title", "gate 5: not checked: prose-", page, lambda v: v.update(title="Ohio law requires this invoice"))
        bad("a legal claim in a form label", "gate 5: not checked: prose-", page, lambda v: v["form"]["labels"].update(bizId="License no. (Ohio law requires it)"))
        bad("one word of a rule changed after the check", "gate 5: not checked: rule-", page, lambda v: v["rules"]["items"][0].update(html=v["rules"]["items"][0]["html"].replace("Texas", "Ohio")))
        bad("a range changed after the check", "gate 5: not checked: range-", page, lambda v: items(v)[0].update(high=9999))
        bad("new legal text with no check", "gate 5: not checked: prose-", page, lambda v: v.update(lede_html="Ohio law requires a license on each invoice."))
        bad("a law record fact changed after the check", "gate 5: not checked: law-", "law/en-US.json", lambda v: v.update(retention="IRS: keep records for 1 year."))
        bad("a stated fact has no link to its source", "the page does not link its source", "tool-pages/freelancer-invoice.json", lambda v: v.update(source_ids=[i for i in v["source_ids"] if i != "irs-rec"]), "/invoice-template/freelancer/")
        bad("no law record", "no law record xx-XX", page, lambda v: v.update(law="xx-XX"))
        bad("too few line items", "gate 4: 7 line items", page, lambda v: v["line_items"].update(items=items(v)[:7]))
        bad("too few ranges", "sourced ranges, need 4", page, lambda v: [i.pop("low") for i in items(v) if i.get("low") is not None])
        bad("range source not on file", "is not in data/sources.json", page, lambda v: items(v)[0].update(src="nope"))
        bad("sample outside its range", "is outside its range", page, lambda v: items(v)[0].update(sample=99999))
        bad("too few rules", "trade rules, need 3", page, lambda v: v["rules"].update(items=v["rules"]["items"][:2]))
        bad("source too old", "was checked", "source-check.json", lambda v: v["tr-plumb"].update(checked="2024-01-01"))
        bad("source status unknown", "status is unknown", "source-check.json", lambda v: v["tr-plumb"].update(status="unknown"))
        bad("source number missing", "status is missing", "source-check.json", lambda v: v["tr-plumb"].update(status="missing"))
        bad("no demand", "gate 7: no demand proof", page, lambda v: v.update(demand=[]))
        bad("demand row unknown", "is not in data/demand.json", page, lambda v: v.update(demand=["no such search"]))
        bad("filled job copied from a sibling", "filled job line also on", page, lambda v: v["form"]["sample"]["items"][0].update(d=load(data / "tool-pages/hvac-invoice.json")["form"]["sample"]["items"][0]["d"]))
        bad("no second filled job", "no second filled job", page, lambda v: v.update(example=None) if False else v["example"].update(items=[]))
        bad("forbidden claim", "gate 8: forbidden text", page, lambda v: v.update(lede_html="Trusted by 5,000 contractors."))
        bad("TODO left in text", "gate 8: forbidden text", page, lambda v: v.update(lede_html="TODO verify this."))
        bad("legal-validity claim", "gate 8: forbidden text", page, lambda v: v.update(lede_html="This form is legally valid."))
        sibling = load(data / "tool-pages/hvac-invoice.json")
        bad("near-duplicate of a sibling", "gate 6: overlap with", page, lambda v: v.update(must_show=sibling["must_show"], line_items=sibling["line_items"], rules=sibling["rules"], faq=sibling["faq"], source_ids=sibling["source_ids"], example={**v["example"]}))  # source_ids too: a page that fails gate 5 never reaches gate 6.
        bad("claim no longer at its code line", "no longer holds", "claims.json", lambda v: v["app_note"][0].update(proof="NOT_IN_THE_APP") if "proof" in v["app_note"][0] else None)

        # 5: break the served tool. If the gate stays green here, it measures nothing.
        js = out / "assets/tool.js"
        original = js.read_text(encoding="utf-8")
        ja = cjk_paths["ja"]
        for name, reason, change, path in [
            ("PDF download writes empty text", "gate 2: PDF lacks", lambda s: s.replace("function pdf(d,fonts){", "function pdf(d,fonts){d=doc(blank());"), SOME_PATH),
            ("form data goes on the network", "privacy: a request holds", lambda s: s.replace("function render(){", "function render(){try{fetch('/x?c='+encodeURIComponent(S.custName))}catch(e){}"), SOME_PATH),
            ("Excel formula is wrong under a right cached value", "Excel formulas give no", lambda s: s.replace("'ROUND(B'+n+'*D'+n+','+DEC+')'", "'ROUND(B'+n+'*D'+n+'*3,'+DEC+')'"), SOME_PATH),
            ("Excel line does not round", "Excel line rounding", lambda s: s.replace("'ROUND(B'+n+'*D'+n+','+DEC+')'", "'B'+n+'*D'+n"), SOME_PATH),
            ("tax rounds down on a half cent", "fixed case: PDF lacks tax", lambda s: s.replace("(n*UNIT).toPrecision(12)", "n*UNIT"), SOME_PATH),
            ("long text falls off the page", "long note did not reach", lambda s: s.replace("function para(s){wrap(s,8.5,R-M).forEach(function(l){need(11);T(l,M,y,8.5);y-=11});y-=5}", "function para(s){var ls=wrap(s,8.5,R-M).slice(0,50);ls.forEach(function(l){need(11);T(l,M,y,8.5);y-=11});y-=5}"), SOME_PATH),
            ("blank PDF prints zero amounts", "the blank PDF prints zero", lambda s: s.replace("d=src?blankDoc(src):doc(s)", "d=doc(s)"), SOME_PATH),
            ("Excel file is broken", "gate 2: Excel file", lambda s: s.replace("function xlsx(d,s){", "function xlsx(d,s){return ['not a zip'];"), SOME_PATH),
            # NIK-865: the CJK checks can fail too.
            ("the embedded font has no ToUnicode map", "gate 3: PDF lost letters", lambda s: s.replace(" /ToUnicode '+(k+4)+' 0 R", ""), ja),
            ("yen prints cents", "server paper differs", lambda s: s.replace("var DEC=L.fmt.decimals!=null?+L.fmt.decimals:2", "var DEC=2"), ja),
            ("the yen tax line prints a wrong amount", "fixed case: PDF lacks tax", lambda s: s.replace("+')':''),fm(t.tax)]", "+')':''),fm(t.tax+1)]"), ja),
            ("a won estimate prints a wrong deposit", "fixed case: PDF lacks deposit", lambda s: s.replace("U.deposit_line+' '+pct(s.depositPct)+'%',fm(t.deposit)]", "U.deposit_line+' '+pct(s.depositPct)+'%',fm(t.deposit+1)]"), cjk_paths["ko"]),
            ("a fr-CA PDF prints US decimal points", "fixed case: PDF lacks", lambda s: s.replace("T(x[1],R-4,y,x[2]?11:9.5,x[2],1)", "T(String(x[1]).replace(/,/g,'.'),R-4,y,x[2]?11:9.5,x[2],1)"), frca_path),
            ("a Latin-1 page fetches a font", "a Latin-1 page loaded a PDF font", lambda s: s.replace("function makePdf(d){", "function makePdf(d){load(FONTS[0]).catch(function(){});"), SOME_PATH),
            # NIK-866: Arabic, Hebrew and Latin-Extended PDF checks can fail too.
            ("Arabic font removed from registry", "gate 3: PDF lost letters", lambda s: s.replace("file:'NotoSansArabic-PDF.ttf'", "file:'missing-arabic.ttf'"), ar_path),
            ("Hebrew font removed from registry", "gate 3: PDF lost letters", lambda s: s.replace("file:'NotoSansHebrew-PDF.ttf'", "file:'missing-hebrew.ttf'"), he_path),
            ("Latin-Ext font removed from registry", "gate 3: PDF lost letters", lambda s: s.replace("file:'NotoSansLatinExt-PDF.ttf'", "file:'missing-latinext.ttf'").replace("file:'NotoSansLGC-PDF.ttf'", "file:'missing-lgc.ttf'"), pl_path),
        ]:
            changed = change(original)
            expect(f"test can break: {name}", changed != original, "")
            js.write_text(changed, encoding="utf-8")
            result = gate_browser.run(base, [path])[path]
            expect(f"browser gate fails: {name}", any(reason in p for p in result), result)
        js.write_text(original, encoding="utf-8")
        server.shutdown()

        # What people really type in a number field.
        from playwright.sync_api import sync_playwright
        server, base = serve(out)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel="chrome")
            pg = browser.new_page()
            pg.goto(base + SOME_PATH)
            pg.wait_for_function("window.__invoice!==undefined")
            for typed, value in [("1,250.50", 1250.5), ("1,250", 1250), ("1,00,000", 100000), ("12,34,567.89", 1234567.89), ("1,2,3", 0), ("$100", 100), ("8.25%", 8.25), ("2 hrs", 2), ("1,5", 1.5), ("1.250,50", 1250.5), ("0.875", 0.875), ("abc", 0), ("", 0), ("1/2", 0), ("1.2.3", 0), ("5-10", 0), ("3 1/2", 0), ("approx. 100", 0), ("2 x 3", 0), ("100 €", 100)]:
                got = pg.evaluate("v=>window.__invoice.parse(v)", typed)
                expect(f"number parse: {typed!r}", got == value, got)
            pg.locator('#items .row [data-i="q"]').first.fill("1/2")
            expect("a number that is not clear gets a warning", "1/2" in pg.inner_text("#missing"), pg.inner_text("#missing"))
            pg.locator('#items .row [data-i="q"]').first.fill("1")
            pg.fill('[data-f="dueDays"]', "99999999999")
            expect("a huge day count does not stop the form", "Download" in pg.inner_text("body") and pg.evaluate("document.getElementById('paper').textContent.length>50"), "")
            pg.fill('[data-f="terms"]', "bad\u000bchar & <x>")
            with pg.expect_download() as d:
                pg.click("#dl-xlsx")
            d.value.save_as(tmp / "ctrl.xlsx")
            expect("a control character does not break Excel", bool(gate_browser.xlsx_values(tmp / "ctrl.xlsx")), "")
            pg.goto(base + de_path)
            pg.wait_for_function("window.__invoice!==undefined")
            for typed, value in [("1,5", 1.5), ("1,250", 1.25), ("1,00,000", 100000), ("1,000,000", 1000000), ("1.250,50", 1250.5)]:
                got = pg.evaluate("v=>window.__invoice.parse(v)", typed)
                expect(f"de-DE number parse: {typed!r}", got == value, got)
            summary = pg.locator(".languages summary")
            summary.focus()
            pg.keyboard.press("Enter")
            expect("language switcher opens with keyboard", pg.locator(".languages").evaluate("e=>e.open"))
            pg.keyboard.press("Tab")
            expect("language links receive keyboard focus", pg.evaluate("document.activeElement.matches('.languages a')"))
            for width in (320, 390, 1440):
                pg.set_viewport_size({"width": width, "height": 844})
                expect(f"language switcher fits viewport {width}", pg.locator(".languages ul").evaluate("e=>{const r=e.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth}"))
            pg.set_viewport_size({"width": 390, "height": 844})
            pg.locator(".languages").scroll_into_view_if_needed()
            pg.screenshot(path=str(Path.home()/".cache/nik-864-engine-mobile.png"))
            # NIK-866: Arabic-Indic parseNum (0.875 / 1.500 / 15%), RTL PDF/DOCX/XLSX markers, embedded subsets, and RTL switcher fit.
            pg.goto(base + ar_path)
            pg.wait_for_function("window.__invoice!==undefined")
            for typed, value in [("٠٫٨٧٥", 0.875), ("0.875", 0.875), ("١٫٢٥٠", 1.25), ("1.500", 1.5), ("١٥٪", 15), ("١٬٢٥٠٫٥٠", 1250.5)]:
                got = pg.evaluate("v=>window.__invoice.parse(v)", typed)
                expect(f"ar-SA number parse: {typed!r}", got == value, got)
            pg.locator(".languages summary").click()
            for width in (320, 390, 1440):
                pg.set_viewport_size({"width": width, "height": 844})
                expect(f"RTL language switcher fits viewport {width}", pg.locator(".languages ul").evaluate("e=>{const r=e.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth}"))
            import zipfile, zlib
            for tag, path, exp_font in [("ar", ar_path, "NotoSansArabic"), ("he", he_path, "NotoSansHebrew"), ("pl", pl_path, "NotoSansLatinExt")]:
                pg.goto(base + path)
                pg.wait_for_function("window.__invoice!==undefined")
                with pg.expect_download() as dl_pdf:
                    pg.click("#dl-pdf")
                pdf_f = tmp / f"w3-{tag}.pdf"
                dl_pdf.value.save_as(pdf_f)
                expect(f"w3 {tag}: PDF under 300 KB", pdf_f.stat().st_size < 300_000, pdf_f.stat().st_size)
                fonts_out = subprocess.run(["pdffonts", str(pdf_f)], capture_output=True, text=True).stdout
                expect(f"w3 {tag}: pdffonts embeds {exp_font} CID subset", bool(re.search(rf"[A-Z]{{6}}\+{exp_font}-PDF\s+CID TrueType\s+Identity-H\s+yes yes yes", fonts_out)), fonts_out)
                if tag in ("ar", "he"):
                    # Inflate FlateDecode streams (content + ToUnicode CMap) so we inspect real PDF operators and CMap entries.
                    pdf_bytes = pdf_f.read_bytes()
                    streams = []
                    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", pdf_bytes, re.S):
                        raw_s = m.group(1)
                        try:
                            streams.append(zlib.decompress(raw_s).decode("latin1"))
                        except zlib.error:
                            streams.append(raw_s.decode("latin1"))
                    all_streams = "\n".join(streams)
                    # Verify RTL PDF mirrors both sides: business header (14 Tf) on right half (x >= 300) and title (20 Tf) on left margin (x = 50.00).
                    expect(f"w3 {tag}: PDF mirrors RTL business header right and title left",
                           bool(re.search(r"BT (?:[345]\d\d)\.\d+ \d+\.\d+ Td /U\d+ 14 Tf", all_streams))
                           and bool(re.search(r"BT 50\.00 \d+\.\d+ Td /U\d+ 20 Tf", all_streams)), "")
                    if tag == "ar":
                        # Verify Lam-Alef ligature ToUnicode (U+FEF5..U+FEFC) emitted in inflated ToUnicode CMap stream.
                        expect("w3 ar: PDF emits Arabic Lam-Alef ligature ToUnicode", bool(re.search(r"<[0-9a-f]{4}>\s*<fef[5-9a-c]>", all_streams, re.I)), "")
                        # Round 2 regression (NIK-867): mixed RTL Arabic + Devanagari keeps Arabic Lam-Alef shaping and RTL order.
                        pg.fill('[data-f="custName"]', 'شركة السلام للسباكة नमस्ते')
                        with pg.expect_download() as dl_mix:
                            pg.click("#dl-pdf")
                        mix_f = tmp / "w3-ar-deva.pdf"
                        dl_mix.value.save_as(mix_f)
                        mix_txt = gate_browser.pdf_text(mix_f)
                        mix_streams = "\n".join(
                            (zlib.decompress(m.group(1)).decode("latin1") if m.group(1).startswith(b"\x78") else m.group(1).decode("latin1"))
                            for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", mix_f.read_bytes(), re.S)
                        )
                        expect("w3+w4 mixed ar+Deva: keeps Arabic Lam-Alef + Devanagari text",
                               "السلام" in mix_txt and all(ch in mix_txt for ch in "नमस्ते")
                               and "feff0928092e0938094d09240947" in mix_streams.lower()
                               and bool(re.search(r"<[0-9a-f]{4}>\s*<fef[5-9a-c]>", mix_streams, re.I)), mix_txt[:300])
                    with pg.expect_download() as dl_doc:
                        pg.click("#dl-docx")
                    doc_f = tmp / f"w3-{tag}.docx"
                    dl_doc.value.save_as(doc_f)
                    doc_xml = zipfile.ZipFile(doc_f).read("word/document.xml").decode("utf-8")
                    expect(f"w3 {tag}: DOCX carries bidiVisual and bCs", "<w:bidiVisual/>" in doc_xml and "<w:bCs/>" in doc_xml, "")
                    with pg.expect_download() as dl_xls:
                        pg.click("#dl-xlsx")
                    xls_f = tmp / f"w3-{tag}.xlsx"
                    dl_xls.value.save_as(xls_f)
                    xls_xml = zipfile.ZipFile(xls_f).read("xl/worksheets/sheet1.xml").decode("utf-8")
                    expect(f"w3 {tag}: XLSX carries rightToLeft=1", 'rightToLeft="1"' in xls_xml, "")
            browser.close()
        server.shutdown()

        # 6: bytes on the server.
        file = out / SOME_PATH.strip("/") / "index.html"
        raw_page = file.read_text(encoding="utf-8")
        for name, reason, changed in [
            ("a human reviewer named on the server", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Reviewer: Jane Doe.</p></main>", 1)),
            ("a page says a person reviewed it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Reviewed by our tax team.</p></main>", 1)),
            ("a page says an attorney reviewed it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>A tax attorney reviewed this page.</p></main>", 1)),
            ("a page says a CPA approved it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Approved by our CPA.</p></main>", 1)),
            ("a page names our reviewers", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Our reviewers read each page.</p></main>", 1)),
            ("a person in JSON-LD", "gate 8: JSON-LD holds", raw_page.replace('"@type": "WebApplication"', '"author": {"@type": "Person", "name": "Jane Doe"}, "@type": "WebApplication"', 1)),
            ("reviewedBy in JSON-LD", "gate 8: JSON-LD holds", raw_page.replace('"@type": "WebApplication"', '"reviewedBy": "Jane Doe", "@type": "WebApplication"', 1)),
            ("a page says an attorney checked it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>A tax attorney checked this page.</p></main>", 1)),
            ("a page says a lawyer wrote it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Written by a tax attorney.</p></main>", 1)),
            ("a page says attorney-approved", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Attorney-approved.</p></main>", 1)),
            ("a page says a lawyer vetted it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Vetted by a lawyer.</p></main>", 1)),
            ("a page says a tax attorney prepared it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Prepared by a tax attorney.</p></main>", 1)),
            ("a page says a legal team looked at it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Our legal team looked over this page.</p></main>", 1)),
            ("a page says a licensed trade wrote it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>A licensed plumber wrote this page.</p></main>", 1)),
            ("a page says a tax team confirmed it", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Our tax team confirmed each fact.</p></main>", 1)),
            ("a page says each number links", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Each number links to its source.</p></main>", 1)),
            ("the not-advice line removed", "does not say 'not tax or legal advice'", raw_page.replace("It is not tax or legal advice.", "", 1)),
            ("rating in JSON-LD", "gate 8: JSON-LD holds", raw_page.replace('"@type": "WebApplication"', '"aggregateRating": {"@type": "AggregateRating"}, "@type": "WebApplication"', 1)),
            ("a 4.9-star claim", "gate 8: forbidden text", raw_page.replace("<title>", "<title>4.9-star app: ", 1)),
            ("claim in the title", "gate 8: forbidden text", raw_page.replace("<title>", "<title>Rated 4.9 stars: ", 1)),
            ("the #1 claim in the description", "gate 8: forbidden text", raw_page.replace('<meta name="description" content="', '<meta name="description" content="The #1 invoice tool. ', 1)),
            ("claim added on the server", "gate 8: forbidden text", raw_page.replace("</main>", "<p>Rated 4.9 by users</p></main>", 1)),
            ("app note changed on the server", "gate 9: the app note differs", raw_page.replace("19 invoice designs", "190 invoice designs", 1)),
            ("same h1 as a sibling", "gate 1: same h1", raw_page.replace("<h1>Plumbing invoice template</h1>", "<h1>HVAC invoice template</h1>", 1)),
        ]:
            expect(f"test can break: {name}", changed != raw_page, "")
            file.write_text(changed, encoding="utf-8")
            res = run(str(ROOT / "check_site.py"), "--dir", str(out), "--data", str(data), "--no-browser")
            expect(f"check_site fails: {name}", res.returncode == 1 and reason in res.stdout, res.stdout[-500:])
        file.write_text(raw_page, encoding="utf-8")

        # 7: a page outside the sitemap. A green one must stop the release; one that gate 8 blocks stays noindex and must not read as green (PR review, 9 Nov 2026).
        map_file = out / "sitemap-en.xml"
        kept_map = map_file.read_text(encoding="utf-8")
        map_file.write_text(re.sub(r"<url>(?:(?!</url>).)*?" + re.escape(SOME_PATH) + r"</loc>.*?</url>", "", kept_map, count=1, flags=re.S), encoding="utf-8")
        expect("test can break: the page left the sitemap", map_file.read_text(encoding="utf-8") != kept_map, "")
        hidden = raw_page.replace("<head>", '<head><meta name="robots" content="noindex">', 1)
        file.write_text(hidden, encoding="utf-8")
        res = run(str(ROOT / "check_site.py"), "--dir", str(out), "--data", str(data), "--no-browser")
        expect("check_site fails: a green page is hidden from search", res.returncode == 1 and "passes every gate but is not in a sitemap" in res.stdout, res.stdout[-500:])
        file.write_text(hidden.replace("</main>", "<p>Rated 4.9 by users</p></main>", 1), encoding="utf-8")
        res = run(str(ROOT / "check_site.py"), "--dir", str(out), "--data", str(data), "--no-browser")
        expect("a page that gate 8 blocks is not called green", "passes every gate" not in res.stdout, res.stdout[-500:])
        shutil.rmtree(file.parent)  # The folder too: the test server answers 200 with a file list for a folder with no index.html.
        res = run(str(ROOT / "check_site.py"), "--dir", str(out), "--data", str(data), "--no-browser")
        expect("check_site fails: a green page is gone from the server", res.returncode == 1 and "the server says 404" in res.stdout, res.stdout[-500:])
        file.parent.mkdir(parents=True)
        file.write_text(raw_page, encoding="utf-8")
        map_file.write_text(kept_map, encoding="utf-8")

        # 8: the source says 87.5 cents, so the page must not round it.
        writer = (out / "invoice-template/freelance-writer/index.html")
        writer_text = writer.read_text(encoding="utf-8") if writer.exists() else ""
        expect("the page prints 0.875, not a rounded number", "0.875" in writer_text and "0.88" not in writer_text, writer.as_posix())
    print(f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
