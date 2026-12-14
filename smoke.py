"""Live browser test. Requires a running server and incurs model/search usage."""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.on("pageerror", lambda e: print(e))
    page.goto("http://127.0.0.1:8771")
    page.locator("#samples button").last.click()
    page.locator("#start").click()
    page.wait_for_selector("#log div")
    page.wait_for_selector("#download:visible, #status.error", timeout=315000)
    print(page.locator("#status").inner_text())
    print(page.locator("#log").inner_text())
    assert page.locator("#download").is_visible()
    assert page.locator("#tasks > div").count() >= 1
    print(page.locator("#usage").text_content())
    assert "Token" in page.locator("#usage").text_content()
    page.locator(".ref").first.click()
    assert page.locator("#sources details[open]").count()
    assert page.locator("#sources mark").first.text_content()
    print(page.locator(".audit").inner_text(timeout=2500))
    with page.expect_download() as download:
        page.locator("#download").click()
    report = download.value.path().read_text(encoding="utf-8")
    assert "https://" in report and "## 资料来源" in report and "> 原文 [" in report
    print(report[:300])
    browser.close()




