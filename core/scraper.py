"""E-commerce-optimized web scraper.

Knows how to extract price, title, and stock status from
common e-commerce platforms automatically, with custom CSS
selector overrides for tricky sites. Includes a Wildberries JSON
API adapter that avoids JS-rendering entirely.
"""

import hashlib
import re
import urllib.parse
import httpx
from bs4 import BeautifulSoup
from dataclasses import dataclass
from typing import Optional


@dataclass
class ProductPage:
    url: str
    title: str
    price: Optional[float]
    currency: str
    in_stock: bool
    raw_text_snippet: str
    raw_hash: str


# ── Generic price extraction patterns ──────────────────────────

PRICE_PATTERNS = [
    # ₽1299, $499.99, ¥299 — currency symbol before digits (up to 7 leading digits)
    r"([\$\¥\€\£฿₩₽₹₪]\s*(\d{1,7}(?:[.,]\d{3})*(?:[.,]\d{1,2})?))",
    # 12 499 руб, 1299 руб, 999 р. — Russian ruble (space or nbsp as thousand separator)
    r"(\d{1,7}(?:\s\d{3})*(?:[.,]\d{1,2})?)\s*(руб(?:лей|ля)?|р\.)",
    # 299.00元, 49.99 USD — digits before other currency units
    r"(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?)\s*(元|块|美元|usd|eur|gbp|hkd|twd)",
    # цена: 1299, Sale: $19.99
    r"(?:sale|price|特价|售价|价格|цена)[:\s]*[\$\¥\€\£฿₩₽₹₪]?\s*(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?)",
]

STOCK_PATTERNS = {
    "in_stock": [
        r"(?:in\s*stock|available|add\s*to\s*cart|buy\s*now|有货|现货|在售|立即购买|加入购物车)",
        r"stock\s*(?:#|number|no)[:\s]*\d+",
        r"(?:в\s*наличии|есть\s*в\s*наличии|купить|добавить\s*в\s*корзину)",
    ],
    "out_of_stock": [
        r"(?:out\s*of\s*stock|sold\s*out|unavailable|discontinued|暂时缺货|已售罄|无货|下架)",
        r"(?:нет\s*в\s*наличии|распродано|нет\s*товара|товар\s*недоступен|снят\s*с\s*продажи)",
    ],
}

CURRENCY_MAP = {
    "$": "USD", "¥": "CNY", "€": "EUR", "£": "GBP",
    "฿": "THB", "₩": "KRW", "₽": "RUB", "₹": "INR",
    "元": "CNY", "块": "CNY",
    "руб": "RUB", "р.": "RUB",
}


async def fetch_page(url: str, timeout: int = 30) -> Optional[str]:
    """Fetch HTML from a URL with a browser-like user-agent."""
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/134.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,ru;q=0.7",
        }
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            return resp.text
    except Exception:
        return None


def _extract_by_selector(soup: BeautifulSoup, selector: str) -> str:
    """Extract text by CSS selector. Returns '' if not found."""
    if not selector:
        return ""
    els = soup.select(selector)
    if not els:
        return ""
    return els[0].get_text(strip=True)


def _extract_price_from_text(text: str) -> Optional[float]:
    """Find first price in text. Returns float or None."""
    for pat in PRICE_PATTERNS:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            raw = m.group(0)
            num_str = re.sub(r"[^\d.,]", "", raw.replace(" ", "").replace(" ", ""))
            if "," in num_str and "." not in num_str:
                num_str = num_str.replace(",", ".")
            elif "," in num_str and "." in num_str:
                if num_str.rindex(",") > num_str.rindex("."):
                    num_str = num_str.replace(".", "").replace(",", ".")
            try:
                return float(num_str)
            except ValueError:
                continue
    return None


def _detect_currency(text: str) -> str:
    for sym, code in CURRENCY_MAP.items():
        if sym in text:
            return code
    if re.search(r'руб|р\.', text, re.IGNORECASE):
        return "RUB"
    return "CNY"


def _check_stock(text: str) -> bool:
    """Heuristic: return True if product appears in stock."""
    text_lower = text.lower()
    for pat in STOCK_PATTERNS["out_of_stock"]:
        if re.search(pat, text_lower):
            return False
    for pat in STOCK_PATTERNS["in_stock"]:
        if re.search(pat, text_lower):
            return True
    return True


def _get_meta_title(soup: BeautifulSoup) -> str:
    t = soup.find("title")
    return t.get_text(strip=True)[:200] if t else ""


def extract_product_page(
    html: str,
    url: str,
    selector_price: str = "",
    selector_title: str = "",
    selector_stock: str = "",
) -> ProductPage:
    """Parse a product page and extract structured data."""
    soup = BeautifulSoup(html, "lxml")

    title = ""
    if selector_title:
        title = _extract_by_selector(soup, selector_title)
    if not title:
        title = _get_meta_title(soup)

    price = None
    price_text = ""
    if selector_price:
        price_text = _extract_by_selector(soup, selector_price)
    if not price_text:
        price_text = soup.get_text(strip=True)[:5000]
    price = _extract_price_from_text(price_text)

    in_stock = True
    if selector_stock:
        stock_text = _extract_by_selector(soup, selector_stock)
        in_stock = _check_stock(stock_text) if stock_text else True
    else:
        in_stock = _check_stock(soup.get_text(strip=True)[:3000])

    currency = _detect_currency(price_text or soup.get_text(strip=True)[:2000])

    full_text = soup.get_text(strip=True)[:5000]
    raw_hash = hashlib.md5(full_text.encode("utf-8")).hexdigest()

    return ProductPage(
        url=url,
        title=title,
        price=price,
        currency=currency,
        in_stock=in_stock,
        raw_text_snippet=full_text[:300],
        raw_hash=raw_hash,
    )


# ── Marketplace-specific adapters ──────────────────────────────

def _detect_marketplace(url: str) -> str:
    host = urllib.parse.urlparse(url).netloc.lower()
    if "wildberries.ru" in host or "wb.ru" in host:
        return "wildberries"
    return "generic"


def _extract_wb_article(url: str) -> Optional[str]:
    """Extract WB article number from product URL."""
    m = re.search(r'/catalog/(\d+)/', url)
    if m:
        return m.group(1)
    m = re.search(r'--(\d+)(?:/|$)', url)
    if m:
        return m.group(1)
    return None


async def _fetch_wildberries(url: str) -> Optional[ProductPage]:
    """Fetch product data from WB card JSON API (no JS rendering needed)."""
    article = _extract_wb_article(url)
    if not article:
        return None
    api_url = (
        f"https://card.wb.ru/cards/detail"
        f"?appType=1&curr=rub&dest=-1257786&nm={article}"
    )
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/134.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
            "Referer": "https://www.wildberries.ru/",
        }
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            resp = await client.get(api_url, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        products = data.get("data", {}).get("products", [])
        if not products:
            return None

        p = products[0]
        price = p.get("salePriceU", 0) / 100
        in_stock = p.get("qty", 0) > 0
        title = p.get("name", "")
        brand = p.get("brand", "")
        full_title = f"{brand} {title}".strip() if brand else title

        raw_text = f"{full_title} {price}"
        raw_hash = hashlib.md5(raw_text.encode("utf-8")).hexdigest()

        return ProductPage(
            url=url,
            title=full_title,
            price=price,
            currency="RUB",
            in_stock=in_stock,
            raw_text_snippet=raw_text[:300],
            raw_hash=raw_hash,
        )
    except Exception:
        return None


async def fetch_product_page(
    url: str,
    selector_price: str = "",
    selector_title: str = "",
    selector_stock: str = "",
) -> Optional[ProductPage]:
    """Unified entry point: routes to marketplace adapter or generic scraper."""
    marketplace = _detect_marketplace(url)

    if marketplace == "wildberries":
        page = await _fetch_wildberries(url)
        if page is not None:
            return page

    html = await fetch_page(url)
    if html is None:
        return None
    return extract_product_page(html, url, selector_price, selector_title, selector_stock)
