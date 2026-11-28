"""
browser_agent.py
Local Playwright browser inspection & product deal extraction agent.
Opens target URLs, interacts with controls/forms or search inputs, scrolls to
load lazy content/images, captures screenshots, extracts visible UI text,
and extracts structured product cards when requested.
"""

import os
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, urljoin

from playwright.sync_api import sync_playwright

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CAPTCHA_MARKERS = [
    "enter the characters you see below",
    "sorry, we just need to make sure you're not a bot",
    "verify it's you",
    "automated access",
    "captcha",
]


class LocalBrowserAgent:
    def __init__(
        self,
        screenshots_dir: str = "data/screenshots",
        headless: Optional[bool] = None,
    ) -> None:
        self.screenshots_dir = Path(screenshots_dir)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)

        if headless is not None:
            self.headless = headless
        else:
            env_val = os.getenv("BROWSER_HEADLESS", os.getenv("HEADLESS", "false")).strip().lower()
            self.headless = env_val in ("1", "true", "yes")

    def _human_pause(self, min_sec: float = 0.25, max_sec: float = 0.6) -> None:
        time.sleep(random.uniform(min_sec, max_sec))

    def _fill_field(self, page: Any, selector: str, value: str) -> None:
        locator = page.locator(selector).first
        locator.wait_for(state="visible", timeout=6000)
        locator.click()
        self._human_pause(0.1, 0.3)
        locator.fill("")
        if value:
            locator.type(str(value), delay=random.randint(25, 60))

    def _detect_bot_challenge(self, page_title: str, body_text: str) -> Optional[str]:
        combined = f"{page_title}\n{body_text}".lower()
        for marker in CAPTCHA_MARKERS:
            if marker in combined:
                return f"Anti-bot / CAPTCHA challenge detected on page ('{marker}')."
        return None

    def _scroll_page_for_lazy_content(self, page: Any, steps: int = 6, pause_sec: float = 0.7) -> None:
        """Scroll incrementally down and back up so lazy-loaded images and badges render."""
        for _ in range(steps):
            page.evaluate(
                """() => {
                    const step = Math.max(400, Math.floor(window.innerHeight * 0.85));
                    window.scrollBy(0, step);
                }"""
            )
            time.sleep(pause_sec + random.uniform(0.1, 0.25))
        self._human_pause(0.3, 0.6)
        page.evaluate("window.scrollTo(0, 0)")
        self._human_pause(0.2, 0.4)

    def _perform_search_if_needed(self, page: Any, search_query: Optional[str]) -> List[str]:
        """If a search_query is supplied and a search box exists, type and submit it."""
        actions: List[str] = []
        if not search_query:
            return actions

        search_selectors = [
            "#twotabsearchtextbox",
            "input[name='field-keywords']",
            "input[type='search']",
            "input[placeholder*='Search' i]",
            "input[aria-label*='Search' i]",
        ]
        for sel in search_selectors:
            loc = page.locator(sel).first
            if loc.count() > 0:
                try:
                    loc.wait_for(state="visible", timeout=3500)
                    loc.click()
                    self._human_pause(0.15, 0.3)
                    loc.fill("")
                    loc.type(search_query, delay=random.randint(30, 65))
                    loc.press("Enter")
                    actions.append(f"searched:{search_query}")
                    page.wait_for_load_state("domcontentloaded", timeout=10000)
                    self._human_pause(0.8, 1.4)
                    return actions
                except Exception:
                    continue

        # Fallback: navigate to Amazon search URL if on amazon domain and no box interacted
        if "amazon." in page.url.lower():
            base = page.url.split("/s?")[0].split("/ref=")[0].rstrip("/")
            if not base.startswith("http"):
                base = "https://www.amazon.com"
            search_url = f"{base}/s?k={quote_plus(search_query)}"
            page.goto(search_url, wait_until="domcontentloaded")
            actions.append(f"search_url:{search_url}")
            self._human_pause(0.8, 1.3)

        return actions

    def _extract_product_cards(self, page: Any, base_url: str, max_cards: int = 40) -> List[Dict[str, Any]]:
        """Extract structured product cards from search results DOM."""
        raw_cards: List[Dict[str, Any]] = page.evaluate(
            """({ maxCards }) => {
                const selectors = [
                    '[data-component-type="s-search-result"]',
                    '.s-result-item[data-asin]',
                    '.s-result-item'
                ];
                let nodes = [];
                for (const sel of selectors) {
                    const found = Array.from(document.querySelectorAll(sel));
                    if (found.length > 0) {
                        nodes = found;
                        break;
                    }
                }

                const cleanPrice = (txt) => {
                    if (!txt) return null;
                    const m = txt.replace(/,/g, '').match(/\\$?\\s*(\\d+(?:\\.\\d{1,2})?)/);
                    return m ? parseFloat(m[1]) : null;
                };

                const cards = [];
                for (const card of nodes) {
                    if (cards.length >= maxCards) break;
                    const asin = card.getAttribute('data-asin') || '';
                    if (card.hasAttribute('data-asin') && !asin.trim()) continue;

                    const fullText = (card.innerText || '').trim();
                    if (!fullText || fullText.length < 15) continue;

                    // Title
                    const titleEl =
                        card.querySelector('h2 a span') ||
                        card.querySelector('h2 span') ||
                        card.querySelector('[data-cy="title-recipe"] span') ||
                        card.querySelector('h2');
                    const title = titleEl ? (titleEl.innerText || titleEl.textContent || '').trim() : '';
                    if (!title) continue;

                    // Product URL
                    const linkEl =
                        card.querySelector('h2 a[href]') ||
                        card.querySelector('a.a-link-normal[href*="/dp/"]') ||
                        card.querySelector('a[href]');
                    const href = linkEl ? (linkEl.getAttribute('href') || '').trim() : '';

                    // Image URL (prefer loaded https src, avoid blank/data:image/gif)
                    const imgEl =
                        card.querySelector('img.s-image') ||
                        card.querySelector('img[src*="m.media-amazon.com"]') ||
                        card.querySelector('img[data-src]') ||
                        card.querySelector('img');
                    let imgSrc = '';
                    if (imgEl) {
                        const cand = [
                            imgEl.getAttribute('src') || '',
                            imgEl.getAttribute('data-src') || '',
                            imgEl.currentSrc || '',
                        ];
                        for (const c of cand) {
                            if (c && c.startsWith('http') && !c.includes('pixel')) {
                                imgSrc = c;
                                break;
                            }
                        }
                    }

                    // Current price & list price
                    const offscreenPrices = Array.from(card.querySelectorAll('.a-price .a-offscreen'))
                        .map(el => (el.textContent || '').trim())
                        .filter(Boolean);

                    let currentPrice = null;
                    let listPrice = null;
                    if (offscreenPrices.length >= 1) {
                        currentPrice = cleanPrice(offscreenPrices[0]);
                    }
                    const strikeEl =
                        card.querySelector('.a-price.a-text-price .a-offscreen') ||
                        card.querySelector('.a-text-strike');
                    if (strikeEl) {
                        listPrice = cleanPrice(strikeEl.textContent || '');
                    } else if (offscreenPrices.length >= 2) {
                        listPrice = cleanPrice(offscreenPrices[1]);
                    }

                    // Discount badge text (e.g., "42% off" or "-42%")
                    let badgePct = null;
                    const pctMatch = fullText.match(/(\\d{1,2})\\s*%\\s*off/i);
                    if (pctMatch) {
                        badgePct = parseFloat(pctMatch[1]);
                    }

                    // Deal badge (e.g., "Black Friday Deal", "Limited time deal")
                    let dealBadge = null;
                    const dealMatch = fullText.match(/(Black Friday Deal|Limited time deal|Lightning deal|Deal of the Day)/i);
                    if (dealMatch) {
                        dealBadge = dealMatch[1];
                    } else if (card.querySelector('[id*="dealBadge"], .a-badge-text')) {
                        const badgeEl = card.querySelector('[id*="dealBadge"], .a-badge-text');
                        const bTxt = (badgeEl.textContent || '').trim();
                        if (bTxt) dealBadge = bTxt;
                    }

                    cards.push({
                        asin,
                        title,
                        price: currentPrice,
                        list_price: listPrice,
                        discount_badge_percent: badgePct,
                        deal_badge: dealBadge,
                        image_url: imgSrc,
                        raw_href: href,
                        snippet: fullText.slice(0, 600),
                    });
                }
                return cards;
            }""",
            {"maxCards": max_cards},
        )

        normalized: List[Dict[str, Any]] = []
        for c in raw_cards:
            price = c.get("price")
            list_price = c.get("list_price")
            badge_pct = c.get("discount_badge_percent")

            calc_pct: Optional[float] = None
            if (
                isinstance(price, (int, float))
                and isinstance(list_price, (int, float))
                and list_price > 0
                and price < list_price
            ):
                calc_pct = round(((list_price - price) / list_price) * 100.0, 1)

            effective_discount = calc_pct if calc_pct is not None else badge_pct

            raw_href = c.get("raw_href") or ""
            product_url = urljoin(base_url, raw_href) if raw_href else ""

            img_url = c.get("image_url") or ""
            if not img_url.startswith("https://"):
                img_url = ""

            normalized.append(
                {
                    "asin": c.get("asin") or "",
                    "title": c.get("title") or "",
                    "price": price,
                    "list_price": list_price,
                    "discount_percent": effective_discount,
                    "deal_badge": c.get("deal_badge"),
                    "image_url": img_url,
                    "product_url": product_url,
                    "snippet": c.get("snippet") or "",
                }
            )

        return normalized

    def inspect_page(
        self,
        url: str,
        field_actions: Optional[List[Dict[str, str]]] = None,
        submit_selector: Optional[str] = None,
        search_query: Optional[str] = None,
        extract_products: bool = False,
    ) -> Dict[str, Any]:
        field_actions = field_actions or []
        timestamp = int(time.time())
        before_screenshot = str(self.screenshots_dir / f"before_{timestamp}.png")
        after_screenshot = str(self.screenshots_dir / f"after_{timestamp}.png")

        result: Dict[str, Any] = {
            "url": url,
            "final_url": url,
            "title": "",
            "http_status": None,
            "extracted_text": "",
            "products": [],
            "bot_challenge": None,
            "before_screenshot": before_screenshot,
            "after_screenshot": after_screenshot,
            "actions_taken": [],
            "success": False,
            "error": None,
        }

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=self.headless,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                )
                context = browser.new_context(
                    viewport={"width": 1366, "height": 860},
                    user_agent=DEFAULT_USER_AGENT,
                    locale="en-US",
                    extra_http_headers={
                        "Accept-Language": "en-US,en;q=0.9",
                        "Upgrade-Insecure-Requests": "1",
                    },
                )
                page = context.new_page()
                page.set_default_timeout(12000)

                response = page.goto(url, wait_until="domcontentloaded")
                if response is not None:
                    result["http_status"] = response.status

                self._human_pause(0.35, 0.7)
                page.screenshot(path=before_screenshot, full_page=False)
                result["actions_taken"].append(f"opened:{url}")

                if search_query:
                    search_actions = self._perform_search_if_needed(page, search_query)
                    result["actions_taken"].extend(search_actions)

                for item in field_actions:
                    if not isinstance(item, dict):
                        continue
                    selector = str(item.get("selector", "")).strip()
                    value = "" if item.get("value") is None else str(item.get("value"))
                    if selector:
                        self._fill_field(page, selector, value)
                        result["actions_taken"].append(f"filled:{selector}={value}")

                if submit_selector:
                    btn = page.locator(submit_selector).first
                    if btn.count() > 0:
                        btn.wait_for(state="visible", timeout=5000)
                        self._human_pause(0.15, 0.35)
                        try:
                            with page.expect_response(lambda r: True, timeout=3000):
                                btn.click()
                        except Exception:
                            btn.click()
                        result["actions_taken"].append(f"clicked:{submit_selector}")
                        page.wait_for_timeout(450)

                scroll_steps = 8 if extract_products else 3
                scroll_pause = 0.75 if extract_products else 0.25
                self._scroll_page_for_lazy_content(page, steps=scroll_steps, pause_sec=scroll_pause)

                page.screenshot(path=after_screenshot, full_page=not extract_products)
                result["final_url"] = page.url
                result["title"] = page.title()

                body_text = page.locator("body").inner_text().strip()
                result["extracted_text"] = body_text[:6000]
                result["bot_challenge"] = self._detect_bot_challenge(result["title"], body_text)

                if extract_products and not result["bot_challenge"]:
                    result["products"] = self._extract_product_cards(page, result["final_url"])

                result["success"] = True

                context.close()
                browser.close()

        except Exception as exc:
            result["error"] = str(exc)
            result["actions_taken"].append(f"error:{exc}")

        return result
