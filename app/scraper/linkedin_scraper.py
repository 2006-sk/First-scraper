"""
Low-volume LinkedIn people search scrape (10–15 results max).
User must complete LinkedIn login manually in the opened browser once.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, quote_plus

from selenium import webdriver
from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

from app.config import get_settings

logger = logging.getLogger(__name__)

# In-browser extraction: multiple layout roots, skip global nav, walk up for card text.
_EXTRACT_PROFILE_ROWS_JS = """
return (function() {
  function normalizeUrl(href) {
    if (!href || href.indexOf('/in/') === -1) return null;
    var u = href.split('?')[0].split('#')[0].replace(/\\/$/, '');
    if (u.indexOf('/in/unavailable') !== -1) return null;
    if (u.indexOf('/edit/') !== -1) return null;
    var ov = u.indexOf('/overlay/');
    if (ov !== -1) u = u.substring(0, ov);
    return u;
  }
  function inGlobalNav(a) {
    var e = a;
    for (var i = 0; i < 6 && e; i++) {
      var tag = (e.tagName || '').toLowerCase();
      if (tag === 'header') return true;
      var role = e.getAttribute && e.getAttribute('role');
      if (role === 'banner') return true;
      var cls = (e.className && e.className.toString) ? e.className.toString() : '';
      if (cls.indexOf('global-nav') !== -1 || cls.indexOf('nav__tertiary') !== -1) return true;
      e = e.parentElement;
    }
    return false;
  }
  var roots = [];
  var main = document.querySelector('main');
  if (main) roots.push(main);
  var rmain = document.querySelector('[role="main"]');
  if (rmain && roots.indexOf(rmain) === -1) roots.push(rmain);
  var listc = document.querySelector('.scaffold-layout__list-container');
  if (listc && roots.indexOf(listc) === -1) roots.push(listc);
  document.querySelectorAll('[class*="search-results"], [class*="search-results-container"]').forEach(function(el) {
    if (roots.indexOf(el) === -1) roots.push(el);
  });
  if (roots.length === 0) roots.push(document.body);

  var seen = new Set();
  var out = [];
  for (var r = 0; r < roots.length; r++) {
    var root = roots[r];
    var anchors = root.querySelectorAll('a[href*="/in/"]');
    for (var j = 0; j < anchors.length; j++) {
      var a = anchors[j];
      if (inGlobalNav(a)) continue;
      var href = normalizeUrl(a.href || '');
      if (!href || seen.has(href)) continue;
      seen.add(href);
      var anchorText = (a.innerText || '').trim().split('\\n')[0].trim();
      var el = a;
      var cardText = '';
      for (var d = 0; d < 14 && el; d++) {
        el = el.parentElement;
        if (!el) break;
        var t = (el.innerText || '').trim();
        if (t.length > 12 && t.length < 4000) {
          cardText = t;
          break;
        }
      }
      out.push({ href: href, anchorText: anchorText, cardText: cardText });
      if (out.length >= 24) return out;
    }
  }
  return out;
})();
"""

# Last-resort: every /in/ anchor in the document (deduped). May include sidebar noise; merge step caps limit.
_EXTRACT_ALL_IN_LINKS_JS = """
return (function() {
  var seen = new Set();
  var out = [];
  document.querySelectorAll('a[href*="/in/"]').forEach(function(a) {
    var href = (a.href || '').split('?')[0].split('#')[0].replace(/\\/$/, '');
    if (href.indexOf('/in/unavailable') !== -1 || href.indexOf('/edit/') !== -1) return;
    var ov = href.indexOf('/overlay/');
    if (ov !== -1) href = href.substring(0, ov);
    if (seen.has(href)) return;
    seen.add(href);
    out.push({
      href: href,
      anchorText: (a.innerText || '').trim().split('\\n')[0].trim(),
      cardText: ''
    });
    if (out.length >= 30) return;
  });
  return out;
})();
"""


def _debug_dir() -> Path:
    root = Path(__file__).resolve().parents[2]
    d = root / "data" / "debug"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save_dom_snapshot(driver: WebDriver, label: str) -> Path | None:
    """Write page HTML for offline inspection (open in browser / editor)."""
    try:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        path = _debug_dir() / f"linkedin_{label}_{ts}.html"
        html = driver.page_source or ""
        path.write_text(html, encoding="utf-8")
        logger.warning("Saved DOM snapshot: %s (%d bytes)", path, len(html))
        print(f"[linkedin_scraper] DOM snapshot saved: {path}")
        return path
    except Exception:
        logger.exception("Could not save DOM snapshot")
        return None


def _maybe_save_dom(driver: WebDriver, settings, label: str, *, force: bool) -> None:
    if force or settings.linkedin_save_dom_always:
        _save_dom_snapshot(driver, label)


def _random_delay() -> None:
    s = get_settings()
    time.sleep(random.uniform(s.selenium_action_delay_min_s, s.selenium_action_delay_max_s))


def _build_driver() -> WebDriver:
    settings = get_settings()
    browser = (settings.selenium_browser or "chrome").strip().lower()

    if browser == "safari":
        from selenium.webdriver.safari.options import Options as SafariOptions

        opts = SafariOptions()
        driver: WebDriver = webdriver.Safari(options=opts)
    else:
        opts = ChromeOptions()
        opts.add_argument("--window-size=1280,900")
        if settings.chrome_user_data_dir:
            opts.add_argument(f"--user-data-dir={settings.chrome_user_data_dir}")
        service = ChromeService(ChromeDriverManager().install())
        driver = webdriver.Chrome(service=service, options=opts)

    driver.set_page_load_timeout(90)
    return driver


def _wait_for_manual_login(driver: WebDriver) -> None:
    """Open LinkedIn; block until the user finishes login and confirms in the terminal."""
    driver.get("https://www.linkedin.com/feed/")
    _random_delay()
    settings = get_settings()
    if sys.stdin.isatty():
        print(
            "\n[linkedin_scraper] Log in to LinkedIn in the browser window if needed.\n"
            "When your feed loads and you are logged in, press ENTER here to continue...\n"
        )
        try:
            input()
        except EOFError:
            logger.warning("EOF on stdin; using grace wait instead.")
            _grace_wait_login(settings.linkedin_login_grace_seconds)
    else:
        print(
            "\n[linkedin_scraper] Non-interactive terminal: log in in the browser window.\n"
            f"Waiting {settings.linkedin_login_grace_seconds} seconds before continuing...\n"
        )
        _grace_wait_login(settings.linkedin_login_grace_seconds)


def _grace_wait_login(seconds: int) -> None:
    time.sleep(max(5, int(seconds)))


def _wait_for_results(driver: WebDriver) -> None:
    """
    Wait for people search URL and any sign that result content exists (SPA-friendly).
    LinkedIn often omits legacy class names; any /in/ link usually means the shell rendered.
    """
    settings = get_settings()
    timeout = max(45, int(settings.linkedin_results_wait_seconds))

    def _people_search_url(d: WebDriver) -> bool:
        u = (d.current_url or "").lower()
        return "search/results/people" in u

    try:
        WebDriverWait(driver, min(60, timeout)).until(lambda d: _people_search_url(d))
    except TimeoutException:
        logger.warning("People search URL not detected; current_url=%s", driver.current_url)

    # Let React / Voyager paint results
    time.sleep(4.0)

    def _any_result_signal(d: WebDriver) -> bool:
        try:
            src = d.page_source or ""
            if "Discover more great results" in src:
                return True
            if d.find_elements(By.CSS_SELECTOR, "li.reusable-search__result-container"):
                return True
            if d.find_elements(By.CSS_SELECTOR, "div[data-view-name='search-entity-result-universal-template']"):
                return True
            if d.find_elements(By.CSS_SELECTOR, "[data-view-name='people-search-result']"):
                return True
            if d.find_elements(By.CSS_SELECTOR, "[role='main'] a[href*='/in/']"):
                return True
            if d.find_elements(By.CSS_SELECTOR, "main a[href*='/in/']"):
                return True
            if d.find_elements(By.CSS_SELECTOR, ".scaffold-layout__list-container a[href*='/in/']"):
                return True
            n_li = d.execute_script(
                "var m=document.querySelector('main#workspace')||document.querySelector('main');"
                "return m ? m.querySelectorAll('[role=\"listitem\"]').length : 0;"
            )
            if n_li and int(n_li) >= 1:
                return True
            n = d.execute_script(
                "return document.querySelectorAll('a[href*=\"/in/\"]').length;"
            )
            return bool(n) and int(n) >= 1
        except Exception:
            return bool(d.find_elements(By.CSS_SELECTOR, "a[href*='/in/']"))

    try:
        WebDriverWait(driver, timeout).until(_any_result_signal)
    except TimeoutException:
        # One more scroll + settle before failing
        _scroll_search_page(driver)
        time.sleep(5.0)
        if not _any_result_signal(driver):
            raise


def _split_geo_urns_csv(csv: str) -> list[str]:
    return [p.strip() for p in (csv or "").split(",") if p.strip()]


def resolve_geo_urns_for_scrape(explicit: list[str] | None) -> list[str]:
    """
    ``explicit`` from the API: ``None`` → use ``Settings.linkedin_geo_urns`` env; a list (possibly empty)
    overrides env (empty list = no location filter).
    """
    if explicit is not None:
        return [str(x).strip() for x in explicit[:25] if str(x).strip()]
    return _split_geo_urns_csv(get_settings().linkedin_geo_urns)[:25]


def build_people_search_url(keywords: str, geo_urns: list[str]) -> str:
    """LinkedIn people search URL. ``geo_urns`` entries are facet id strings (e.g. United States ``103644278``)."""
    q = quote_plus(keywords)
    base = f"https://www.linkedin.com/search/results/people/?keywords={q}"
    if not geo_urns:
        return base
    payload = quote(json.dumps([str(x) for x in geo_urns]))
    return f"{base}&geoUrn={payload}"


def _normalize_profile_url(href: str) -> str | None:
    if not href or "/in/" not in href:
        return None
    h = href.strip()
    if h.startswith("/"):
        h = f"https://www.linkedin.com{h}"
    if not h.startswith("http"):
        return None
    # Strip query/fragment; keep /in/slug (LinkedIn often adds miniProfileUrn=… which is valid)
    base = h.split("?")[0].split("#")[0].rstrip("/")
    if "/edit/" in base:
        return None
    if "/overlay/" in base:
        base = base.split("/overlay/")[0].rstrip("/")
    if "/in/unavailable" in base.lower():
        return None
    if not re.search(r"linkedin\.com/in/[^/]+/?$", base, re.I):
        return None
    return base


def _extract_degree(card_text: str) -> str:
    for label in ("1st", "2nd", "3rd"):
        if re.search(rf"\b{label}\b", card_text, re.I):
            return f"{label} connection"
    return ""


_EXTRACT_DISCOVER_MORE_JS = """
return (function() {
  var main = document.querySelector('main#workspace') || document.querySelector('main');
  if (!main) return [];
  var items = Array.from(main.querySelectorAll('[role="listitem"]'));
  var out = [];
  for (var i = 0; i < items.length; i++) {
    var li = items[i];
    var full = (li.innerText || '').trim();
    if (full.indexOf('Discover more great') !== -1) continue;
    if (full.indexOf('Are these results helpful') !== -1) continue;
    if (full.length < 12) continue;
    var ps = Array.from(li.querySelectorAll('p')).map(function(p) {
      return (p.innerText || '').trim();
    }).filter(Boolean);
    if (ps.length === 0) continue;
    var headline = ps[0] || '';
    var loc = ps.length > 1 ? ps[1] : '';
    var img = li.querySelector('img[src*="licdn"], img[src*="licdn.com"]');
    var imgSrc = img ? (img.getAttribute('src') || '') : '';
    out.push({headline: headline, location: loc, imgSrc: imgSrc, cardText: full});
    if (out.length >= 24) break;
  }
  return out;
})();
"""


def _parse_discover_more_locked_results(driver: WebDriver, limit: int) -> list[dict]:
    """
    LinkedIn often omits ``/in/`` links for out-of-network rows (\"Discover more great results\") —
    cards only repeat the search URL. We still extract visible title + location + image URL and
    assign a stable synthetic ``profile_url`` so the pipeline can store and rank something honest.
    """
    try:
        raw = driver.execute_script(_EXTRACT_DISCOVER_MORE_JS)
    except Exception as e:
        logger.warning("discover-more extract failed: %s", e)
        return []
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if len(out) >= limit:
            break
        if not isinstance(item, dict):
            continue
        hl = str(item.get("headline") or "").strip()
        if not hl:
            continue
        loc = str(item.get("location") or "").strip()
        img = str(item.get("imgSrc") or "")
        card = str(item.get("cardText") or "")
        key_src = f"{img}|{hl}|{loc}"
        hkey = hashlib.sha256(key_src.encode("utf-8", errors="ignore")).hexdigest()[:16]
        # Opaque id — not a LinkedIn profile URL (avoid fake /in/slug links).
        url = f"urn:li:scrape:srp:{hkey}"
        name = hl.split("@")[0].strip() if "@" in hl else hl
        if len(name) > 100:
            name = name[:100]
        if not name:
            name = "LinkedIn member"
        headline = hl + (" · " + loc if loc else "")
        out.append(
            {
                "name": name,
                "headline": headline,
                "profile_url": url,
                "connection_degree": _extract_degree(card) or "beyond 3rd (no /in/ in page)",
            }
        )
    if out:
        logger.info("Parsed %d row(s) from Discover-more / obscured layout (synthetic urn:li:scrape:srp:*)", len(out))
    return out


def _main_has_profile_in_links(driver: WebDriver) -> bool:
    """True when the SPA already exposes at least one ``/in/`` profile anchor under ``main``."""
    try:
        n = driver.execute_script(
            "var m=document.querySelector('main#workspace')||document.querySelector('main');"
            "return m ? m.querySelectorAll('a[href*=\"/in/\"]').length : 0;"
        )
        return bool(n) and int(n) >= 1
    except Exception:
        return bool(driver.find_elements(By.CSS_SELECTOR, "main a[href*='/in/']"))


def _infer_headline(name: str, card_text: str) -> str:
    lines = [ln.strip() for ln in (card_text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    noise = re.compile(r"^(view|connect|message|follow|more|\.{3})$", re.I)
    for i, ln in enumerate(lines):
        if noise.match(ln):
            continue
        if ln == name and i + 1 < len(lines):
            return lines[i + 1]
        if i > 0 and ln != name and len(ln) > 4:
            return ln
    for ln in lines:
        if ln != name and not noise.match(ln) and len(ln) > 8:
            return ln
    return ""


def _parse_cards_via_js(driver: WebDriver, limit: int) -> list[dict]:
    """Extract people rows in the browser (adapts across several LinkedIn DOM roots)."""
    raw: list | None = None
    try:
        raw = driver.execute_script(_EXTRACT_PROFILE_ROWS_JS)
    except Exception as e:
        logger.warning("execute_script profile extract failed: %s", e)
        raw = None
    if not isinstance(raw, list) or len(raw) == 0:
        try:
            raw = driver.execute_script(_EXTRACT_ALL_IN_LINKS_JS)
            logger.info("JS root extract empty; used document-wide /in/ scan (%d raw)", len(raw or []))
        except Exception as e:
            logger.warning("document-wide /in/ scan failed: %s", e)
            raw = []
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if len(out) >= limit:
            break
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or "")
        url = _normalize_profile_url(href)
        if not url:
            continue
        name = (str(item.get("anchorText") or "")).strip() or "Unknown"
        card = str(item.get("cardText") or "")
        headline = _infer_headline(name, card)
        if not headline and card:
            lines = [ln.strip() for ln in card.splitlines() if ln.strip()]
            if len(lines) >= 2:
                headline = " · ".join(lines[1 : min(4, len(lines))])
        out.append(
            {
                "name": name or "Unknown",
                "headline": headline,
                "profile_url": url,
                "connection_degree": _extract_degree(card),
            }
        )
    return out


def _dedupe_merge_rows(rows: Iterable[dict], limit: int) -> list[dict]:
    """Merge duplicate profile_url rows; prefer richer headline / non-unknown name."""
    by_url: dict[str, dict] = {}
    for r in rows:
        u = (r.get("profile_url") or "").strip()
        if not u:
            continue
        if u not in by_url:
            by_url[u] = {
                "name": r.get("name") or "Unknown",
                "headline": (r.get("headline") or "").strip(),
                "profile_url": u,
                "connection_degree": (r.get("connection_degree") or "").strip(),
            }
            continue
        cur = by_url[u]
        nh = (r.get("headline") or "").strip()
        if len(nh) > len(cur.get("headline") or ""):
            cur["headline"] = nh
        nn = (r.get("name") or "").strip()
        if cur.get("name") in ("", "Unknown") and nn:
            cur["name"] = nn
        nd = (r.get("connection_degree") or "").strip()
        if nd and not cur.get("connection_degree"):
            cur["connection_degree"] = nd
    merged = list(by_url.values())
    return merged[:limit]


def _scroll_search_page(driver: WebDriver) -> None:
    """Light scroll so lazy-loaded result cards can mount."""
    for y in (420, 960, 1400, 0):
        try:
            driver.execute_script("window.scrollTo(0, arguments[0]);", y)
        except Exception:
            break
        time.sleep(0.55)


def _parse_cards_fallback_profile_links(driver: WebDriver, limit: int) -> list[dict]:
    """
    When legacy card selectors miss the page, collect unique /in/ profile links under ``main``.
    Works with "Discover more great results" and similar layouts.
    """
    results: list[dict] = []
    seen_urls: set[str] = set()
    anchors = []
    for sel in (
        ".scaffold-layout__list-container a[href*='/in/']",
        "main a[href*='/in/']",
    ):
        try:
            anchors = driver.find_elements(By.CSS_SELECTOR, sel)
            if anchors:
                break
        except Exception:
            continue
    if not anchors:
        try:
            anchors = driver.find_elements(By.XPATH, "//a[contains(@href,'/in/')]")
        except Exception:
            anchors = []

    for a in anchors:
        if len(results) >= limit:
            break
        href = a.get_attribute("href") or ""
        profile_url = _normalize_profile_url(href)
        if not profile_url or profile_url in seen_urls:
            continue
        if "/in/unavailable" in profile_url.lower():
            continue
        seen_urls.add(profile_url)

        name = (a.text or "").strip().split("\n")[0].strip() or "Unknown"
        headline = ""
        full_text = ""
        container = None
        try:
            container = a.find_element(
                By.XPATH,
                "./ancestor::div[contains(@class,'entity-result')][1]",
            )
            full_text = container.text or ""
        except NoSuchElementException:
            try:
                container = a.find_element(By.XPATH, "./ancestor::li[1]")
                full_text = container.text or ""
            except NoSuchElementException:
                container = None

        if full_text:
            lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
            if lines:
                if name == "Unknown" or not name:
                    name = lines[0]
                # Heuristic: second non-empty line is often headline / location block
                if len(lines) > 1 and lines[1] != name:
                    headline = lines[1]
                if len(lines) > 2 and not headline:
                    headline = lines[1] + " · " + lines[2]

        if container is not None:
            for sub_sel in (
                ".entity-result__primary-subtitle",
                "div.entity-result__primary-subtitle",
                ".artdeco-entity-lockup__subtitle",
                "[class*='subtitle']",
            ):
                try:
                    el = container.find_element(By.CSS_SELECTOR, sub_sel)
                    t = el.text.strip()
                    if t and t != name:
                        headline = t
                        break
                except NoSuchElementException:
                    continue

        degree = _extract_degree(full_text)

        results.append(
            {
                "name": name or "Unknown",
                "headline": headline,
                "profile_url": profile_url,
                "connection_degree": degree,
            }
        )

    return results


def _parse_legacy_card_containers(driver: WebDriver, limit: int) -> list[dict]:
    """Classic LinkedIn card selectors (entity-result list rows)."""
    results: list[dict] = []
    seen_urls: set[str] = set()

    card_selectors = [
        "li.reusable-search__result-container",
        "div[data-view-name='search-entity-result-universal-template']",
        "div[data-view-name='people-search-result']",
        "li.pserp-result__item",
    ]
    cards = []
    for sel in card_selectors:
        found = driver.find_elements(By.CSS_SELECTOR, sel)
        if found:
            cards = found
            break

    for card in cards[: limit * 3]:
        try:
            full_text = card.text or ""
        except NoSuchElementException:
            full_text = ""

        name = ""
        headline = ""
        profile_url: str | None = None

        for link_sel in (
            "a[data-test-app-aware-link]",
            "a.app-aware-link",
            "span.entity-result__title-text a",
            "a[href*='/in/']",
        ):
            try:
                link_el = card.find_element(By.CSS_SELECTOR, link_sel)
                href = link_el.get_attribute("href") or ""
                profile_url = _normalize_profile_url(href)
                if profile_url:
                    name = (link_el.text or "").strip().split("\n")[0].strip()
                    break
            except NoSuchElementException:
                continue

        if not profile_url or profile_url in seen_urls:
            continue
        seen_urls.add(profile_url)

        for sub_sel in (
            ".entity-result__primary-subtitle",
            "div.entity-result__primary-subtitle",
            ".artdeco-entity-lockup__subtitle",
        ):
            try:
                headline = card.find_element(By.CSS_SELECTOR, sub_sel).text.strip()
                if headline:
                    break
            except NoSuchElementException:
                continue

        if not name:
            try:
                title = card.find_element(By.CSS_SELECTOR, ".entity-result__title-text")
                name = (title.text or "").strip().split("\n")[0].strip()
            except NoSuchElementException:
                name = "Unknown"

        degree = _extract_degree(full_text)

        results.append(
            {
                "name": name or "Unknown",
                "headline": headline,
                "profile_url": profile_url,
                "connection_degree": degree,
            }
        )
        if len(results) >= limit:
            break

    return results


def _parse_cards(driver: WebDriver, limit: int) -> list[dict]:
    """Merge obscured SRP cards + JS + legacy CSS + Selenium /in/ fallback."""
    combined: list[dict] = []
    if not _main_has_profile_in_links(driver):
        combined.extend(_parse_discover_more_locked_results(driver, limit))
    combined.extend(_parse_cards_via_js(driver, max(limit * 2, 15)))
    combined.extend(_parse_legacy_card_containers(driver, limit))
    uniq = {x.get("profile_url") for x in combined if x.get("profile_url")}
    if len(uniq) < max(2, min(5, limit)):
        logger.info("Sparse parse (%d unique); adding main-link fallback", len(uniq))
        combined.extend(_parse_cards_fallback_profile_links(driver, limit))
    rows = _dedupe_merge_rows(combined, limit)
    logger.info(
        "Parsed %d profile row(s) after merge (obscured layout if needed + JS + legacy + fallback)",
        len(rows),
    )
    return rows


def dump_people_search_raw_html(company: str, role: str, geo_urns: list[str] | None = None) -> dict[str, Any]:
    """
    Open the people search URL after manual login, wait for the SPA to paint, then save
    ``page_source`` to ``data/debug/`` (no strict waits, no parsing). Use this to build
    selectors offline from real HTML.
    """
    settings = get_settings()
    keywords = f"{company} {role}".strip()
    gids = resolve_geo_urns_for_scrape(geo_urns)
    url = build_people_search_url(keywords, gids)

    driver = _build_driver()
    try:
        _wait_for_manual_login(driver)
        _random_delay()
        driver.get(url)
        _random_delay()
        wait_sec = max(5, int(settings.linkedin_raw_capture_wait_seconds))
        logger.info("Raw capture: sleeping %s s for LinkedIn SPA (no selector wait)", wait_sec)
        print(f"\n[linkedin_scraper] Raw capture: waiting {wait_sec}s for page to render, then saving HTML...\n")
        time.sleep(float(wait_sec))
        _scroll_search_page(driver)
        time.sleep(2.0)

        html = driver.page_source or ""
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        ddir = _debug_dir()
        stamped = ddir / f"raw_people_search_{ts}.html"
        latest = ddir / "raw_people_search_latest.html"
        meta_path = ddir / f"raw_people_search_{ts}.meta.json"

        stamped.write_text(html, encoding="utf-8")
        latest.write_text(html, encoding="utf-8")

        in_link_count = 0
        try:
            in_link_count = int(
                driver.execute_script(
                    "return document.querySelectorAll('a[href*=\"/in/\"]').length;"
                )
                or 0
            )
        except Exception:
            pass

        meta: dict[str, Any] = {
            "requested_url": url,
            "current_url": driver.current_url or "",
            "company": company,
            "role": role,
            "keywords": keywords,
            "geo_urns": gids,
            "html_stamped": str(stamped.resolve()),
            "html_latest": str(latest.resolve()),
            "meta_json": str(meta_path.resolve()),
            "html_bytes": len(html.encode("utf-8")),
            "approx_in_anchor_count": in_link_count,
            "note": "Open the .html in a browser; use DevTools to design selectors for linkedin_scraper.py",
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        logger.warning("Raw people-search HTML saved: %s", stamped)
        print(
            f"[linkedin_scraper] Saved:\n  {stamped}\n  {latest} (latest copy)\n  {meta_path}\n"
            f"  (/in/ anchors visible in DOM ≈ {in_link_count})\n"
        )
        return meta
    finally:
        try:
            driver.quit()
        except Exception:
            logger.exception("Failed to close WebDriver cleanly.")


def scrape_people_search(
    company: str, role: str, max_results: int | None = None, geo_urns: list[str] | None = None
) -> list[dict]:
    """
    Open people search for ``company`` + ``role``, return up to ``max_results`` profiles.
    Caps at 15. Assumes manual login completed via terminal prompt.

    **Return value:** each element is a plain ``dict`` built only from the DOM (no LinkedIn API):

    - ``name`` (str): visible name or title line when the name is blurred.
    - ``headline`` (str): subtitle / title + location style text when available.
    - ``profile_url`` (str): normalized ``https://www.linkedin.com/in/…`` when LinkedIn exposes
      it; otherwise a stable synthetic ``urn:li:scrape:srp:<hex>`` (not a public profile link).
    - ``connection_degree`` (str): e.g. ``2nd connection``, or a short note when unknown / obscured.

    Selenium does **not** return raw HTML or cookies from this function—only the parsed rows above.
    Use ``dump_people_search_raw_html`` to save full ``page_source`` for debugging.
    """
    settings = get_settings()
    limit = max_results or settings.max_profiles
    limit = max(1, min(int(limit), 15))

    keywords = f"{company} {role}".strip()
    gids = resolve_geo_urns_for_scrape(geo_urns)
    url = build_people_search_url(keywords, gids)
    if gids:
        logger.info("People search geo filter: %s", gids)

    driver = _build_driver()
    try:
        _wait_for_manual_login(driver)
        _random_delay()
        driver.get(url)
        _random_delay()
        try:
            _wait_for_results(driver)
        except TimeoutException:
            _save_dom_snapshot(driver, "wait_results_timeout")
            logger.error(
                "Timed out waiting for search results. URL=%s — open latest data/debug/*.html",
                driver.current_url,
            )
            raise
        _random_delay()
        _scroll_search_page(driver)
        _random_delay()
        _maybe_save_dom(driver, settings, "before_parse", force=False)
        rows = _parse_cards(driver, limit)
        if not rows and settings.linkedin_save_dom_on_empty:
            _save_dom_snapshot(driver, "zero_rows_after_parse")
        elif settings.linkedin_save_dom_always:
            _save_dom_snapshot(driver, "after_parse")
        return rows
    finally:
        try:
            driver.quit()
        except Exception:
            logger.exception("Failed to close WebDriver cleanly.")
