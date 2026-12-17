"""Exercise the generated local comparison page in a clean browser context."""
import csv
import io
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent / "output"


def check(page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto((OUT / "panel.html").resolve().as_uri())
    page.set_default_timeout(6000)

    def select(field, value):
        page.select_option("#"+field, value)

    def expect(status):
        assert status in page.inner_text("#fit"), page.inner_text("#note")

    def value(field, v):
        page.fill("#"+field, v)

    assert page.locator("#pick option").count() == 1877
    expect("Выход")
    assert "слева" in page.inner_text("#note") and "справа" in page.inner_text("#note")
    page.screenshot(path=OUT/"proof.png", full_page=True)
    page.click("#shrink")
    expect("пределах")
    value("translation","Д\nЁ\nД")
    expect("Выход")
    assert "сверху" in page.inner_text("#note") and "снизу" in page.inner_text("#note")
    value("translation","Эко")
    value("dx","-60")
    expect("Выход")
    value("dx","0")
    value("translation","é")
    expect("Отсутствуют")
    page.check("#nfd")
    expect("диакритику")
    for text in ["العربية","œ","Æ"]:
        value("translation",text)
        expect("Отсутствуют")
    page.click("#reset")
    select("font","1")
    expect("Выход")
    select("pick","EN-0")
    value("translation","Путь")
    expect("неизвестен")
    value("width","100")
    value("height","40")
    expect("пределах")
    select("bind","R1161")
    expect("пределах")
    select("bind","")
    expect("неизвестен")
    for group, n in {"MCU":191,"NOR":1105,"mask":364,"labels":16,
                     "ZH1":132,"ZH2":132,"EN":132,"ZH3":185}.items():
        select("group",group)
        assert page.locator("#pick option").count()==n
    with page.expect_download() as download:
        page.click("#backup")
    backup=download.value.path()
    assert json.loads(backup.read_text(encoding="utf8"))["entries"]["EN-0"]["translation"]=="Путь"
    page.set_input_files("#file",backup)
    page.wait_for_function("document.querySelector('#storage').textContent.includes('загружены')")
    with page.expect_download() as download:
        page.click("#export")
    rows=list(csv.reader(io.StringIO(download.value.path().read_text(encoding="utf-8-sig"))))
    assert len(rows)==1878 and len({len(row) for row in rows})==1
    assert len({row[0] for row in rows[1:]})==1877
    assert not errors, errors
    print("OK: 1877 entries, four sides, fonts, NFD, masks, JSON, CSV")


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="msedge",headless=True)
        check(browser.new_page(viewport={"width":1280,"height":960}))
        browser.close()
