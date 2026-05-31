# collect_metadata_append.py
# Step 1: 用 Playwright 分段扫描 Textile Exchange Knowledge Center，并追加写入 metadata.csv
#
# 相比原版 collect_metadata.py，本版适合被限流时分批运行：
#   1. 可以设置起始页和终止页：--start-page 1 --end-page 5
#   2. 每处理完一个详情页就立刻 append 到 CSV，中途断了也不会白跑
#   3. 再次运行时会读取已有 metadata.csv，自动跳过已成功采集过的 detail_url
#   4. 如果已有记录是 error，会允许下一次重试
#
# 安装：
#   pip install playwright
#   playwright install chromium
#
# 示例：
#   python collect_metadata_append.py --start-page 1 --end-page 5 --delay-ms 8000
#   python collect_metadata_append.py --start-page 6 --end-page 10 --delay-ms 8000
#   python collect_metadata_append.py --start-page 11 --max-pages 5 --delay-ms 10000
#   python collect_metadata_append.py --start-page 1 --end-page 3 --headless
#
# 注意：
#   --reset 会删除已有 metadata.csv，重新开始，不要随便加。

import argparse
import asyncio
import csv
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError


BASE_URL = "https://textileexchange.org/knowledge-center/"
DEFAULT_OUTPUT_CSV = "metadata.csv"
DEFAULT_START_PAGE = 1
DEFAULT_END_PAGE = 50
DEFAULT_DELAY_MS = 8000

FILE_EXTS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv",
    ".zip", ".ppt", ".pptx"
)

FIELDNAMES = [
    "list_page",
    "title",
    "detail_url",
    "file_url",
    "file_name_from_url",
    "file_ext",
    "tags",
    "status",
    "error",
    "collected_at",
]


def clean_text(s: str) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", s).strip()


def is_detail_url(url: str) -> bool:
    """
    判断是否像 Knowledge Center 资源详情页。

    只要 URL 结构是 /knowledge-center/<resource_type>/<slug>/，就先收进清单。
    这样可以覆盖 video-series 等页面，避免列表页明明有 12 个卡片却只抓到 11 个。
    """
    try:
        p = urlparse(url)
    except Exception:
        return False

    if p.scheme not in ("http", "https"):
        return False

    if p.netloc not in ("textileexchange.org", "www.textileexchange.org"):
        return False

    if "sf_paged" in p.query:
        return False

    path = p.path.strip("/")
    parts = [x for x in path.split("/") if x]

    # 至少 knowledge-center / type / slug 三段
    if len(parts) < 3:
        return False

    if parts[0] != "knowledge-center":
        return False

    # 排除明显不是资源详情页的固定入口
    blocked_second_parts = {
        "page",
        "tag",
        "category",
        "topic",
        "standard",
        "materials",
        "audience",
        "language",
        "access",
    }
    if parts[1] in blocked_second_parts:
        return False

    return True


def is_file_url(url: str) -> bool:
    try:
        path = urlparse(url).path.lower()
    except Exception:
        return False
    return path.endswith(FILE_EXTS)


def guess_ext(url: str) -> str:
    path = urlparse(url).path
    name = Path(path).name
    suffix = Path(name).suffix.lower()
    if suffix:
        return suffix
    return ""


def guess_filename_from_url(url: str) -> str:
    path = urlparse(url).path
    name = Path(path).name
    return name


def safe_join_tags(tags):
    cleaned = []
    seen = set()
    for t in tags:
        t = clean_text(t)
        if not t:
            continue
        key = t.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(t)
    return " | ".join(cleaned)


def make_list_url(page_num: int) -> str:
    if page_num <= 1:
        return BASE_URL
    return f"{BASE_URL}?sf_paged={page_num}"


def ensure_csv(output_csv: Path, reset: bool = False):
    """
    确保 CSV 存在并有表头。
    reset=True 时删除旧文件重建。
    """
    output_csv.parent.mkdir(parents=True, exist_ok=True)

    if reset and output_csv.exists():
        output_csv.unlink()

    need_header = (not output_csv.exists()) or output_csv.stat().st_size == 0

    if need_header:
        with output_csv.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            writer.writeheader()


def load_existing_done_urls(output_csv: Path):
    """
    读取已有 CSV，返回已经成功处理过的 detail_url。

    注意：
    - status=error 的记录不算 done，下一次可以重试。
    - status=ok / no_file_url 都算 done。
    - 有 file_url 的也算 done。
    """
    done = set()

    if not output_csv.exists() or output_csv.stat().st_size == 0:
        return done

    try:
        with output_csv.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                detail_url = clean_text(row.get("detail_url", ""))
                status = clean_text(row.get("status", ""))
                file_url = clean_text(row.get("file_url", ""))

                if not detail_url:
                    continue

                if file_url or status in ("ok", "no_file_url"):
                    done.add(detail_url)

    except Exception as e:
        print(f"[WARN] 读取已有 CSV 失败，将不跳过旧 URL：{e}")

    return done


def append_row(output_csv: Path, row: dict):
    """
    追加一行，并立即 flush 到磁盘。
    """
    safe_row = {}
    for key in FIELDNAMES:
        safe_row[key] = row.get(key, "")

    with output_csv.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writerow(safe_row)
        f.flush()
        os.fsync(f.fileno())


async def safe_goto(page, url: str, timeout: int = 45000, retries: int = 3):
    """
    更稳的 goto：失败后重试，避免某个分页偶发卡住导致整个任务中断。
    """
    last_error = None

    for attempt in range(1, retries + 1):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            return True, ""
        except Exception as e:
            last_error = e
            print(f"  [WARN] goto failed attempt={attempt}/{retries}: {url} | {repr(e)}")
            try:
                await page.wait_for_timeout(2000)
            except Exception:
                pass

    return False, repr(last_error)


async def get_all_links(page):
    """
    返回页面上所有 a 标签的 text + href。
    """
    try:
        links = await page.locator("a").evaluate_all("""
            els => els.map(a => ({
                text: (a.innerText || a.textContent || '').trim(),
                href: a.href || ''
            }))
        """)
    except Exception:
        links = []

    result = []
    for item in links:
        text = clean_text(item.get("text", ""))
        href = item.get("href", "")
        if href:
            result.append({"text": text, "href": href})
    return result


async def collect_detail_links_from_list_page(page, list_url: str, delay_ms: int):
    """
    打开一个列表页，提取该页所有资源详情页链接。
    """
    ok, err = await safe_goto(page, list_url)
    if not ok:
        print(f"  [ERROR] list page goto failed: {err}")
        return {}

    await page.wait_for_timeout(delay_ms)

    links = await get_all_links(page)

    detail_map = {}
    for item in links:
        text = item["text"]
        href = item["href"]

        if not is_detail_url(href):
            continue

        # 同一个 href 可能有标题链接和 Download 链接。
        # 优先保留更像标题的文本，忽略纯 Download。
        old = detail_map.get(href, "")
        lower_text = text.lower()

        if not old:
            detail_map[href] = text
        elif lower_text not in ("download", "download file", "read more"):
            if len(text) > len(old):
                detail_map[href] = text

    return detail_map


async def extract_detail_page(page, detail_url: str, list_title: str, list_page: int, delay_ms: int):
    """
    打开详情页，提取标题、下载文件链接、页面标签。
    """
    row = {
        "list_page": list_page,
        "title": list_title or "",
        "detail_url": detail_url,
        "file_url": "",
        "file_name_from_url": "",
        "file_ext": "",
        "tags": "",
        "status": "ok",
        "error": "",
        "collected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    try:
        ok, err = await safe_goto(page, detail_url)
        if not ok:
            row["status"] = "error"
            row["error"] = "detail page goto failed: " + err
            return row

        await page.wait_for_timeout(delay_ms)

        # 标题优先用 h1，取不到就用列表页标题
        try:
            h1 = await page.locator("h1").first.inner_text(timeout=8000)
            h1 = clean_text(h1)
            if h1:
                row["title"] = h1
        except Exception:
            pass

        links = await get_all_links(page)

        # 提取一些可读标签，主要用于后续筛选，不保证 100% 精准
        tag_candidates = []
        for item in links:
            text = clean_text(item["text"])
            href = item["href"]
            if not text:
                continue

            # 这些通常是筛选/标签链接
            if "knowledge-center" in href and not is_detail_url(href):
                if len(text) <= 80 and text.lower() not in ("download", "download file"):
                    tag_candidates.append(text)

        row["tags"] = safe_join_tags(tag_candidates)

        # 找下载链接
        file_candidates = []

        for item in links:
            text = clean_text(item["text"]).lower()
            href = item["href"]

            if not href:
                continue

            if "download file" in text:
                file_candidates.append(href)
            elif text == "download":
                file_candidates.append(href)
            elif is_file_url(href):
                file_candidates.append(href)

        # 去重，并优先选择像文件直链的 URL
        unique = []
        seen = set()
        for u in file_candidates:
            if u not in seen:
                seen.add(u)
                unique.append(u)

        if unique:
            direct_files = [u for u in unique if is_file_url(u)]
            file_url = direct_files[0] if direct_files else unique[0]
            row["file_url"] = file_url
            row["file_name_from_url"] = guess_filename_from_url(file_url)
            row["file_ext"] = guess_ext(file_url)
            row["status"] = "ok"
        else:
            row["status"] = "no_file_url"

    except PlaywrightTimeoutError as e:
        row["status"] = "error"
        row["error"] = f"timeout: {e}"
    except Exception as e:
        row["status"] = "error"
        row["error"] = repr(e)

    return row


async def run(args):
    output_csv = Path(args.output)
    ensure_csv(output_csv, reset=args.reset)

    done_urls = load_existing_done_urls(output_csv)
    print(f"[INFO] 已有成功记录 detail_url 数量：{len(done_urls)}")
    print(f"[INFO] 本次扫描页码范围：{args.start_page} - {args.end_page}")
    print(f"[INFO] 输出 CSV：{output_csv.resolve()}")

    current_run_seen = set()

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=args.headless)

        context = await browser.new_context(
            accept_downloads=False,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
        )

        page = await context.new_page()

        print("\n========== Step 1: 分段扫描列表页，并逐条追加 metadata ==========")

        total_found = 0
        total_appended = 0
        total_skipped = 0

        for page_num in range(args.start_page, args.end_page + 1):
            list_url = make_list_url(page_num)
            print(f"\n[LIST] page={page_num} url={list_url}")

            try:
                detail_map = await collect_detail_links_from_list_page(
                    page, list_url, args.delay_ms
                )
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f"  [ERROR] 列表页失败：{e}")
                continue

            print(f"  found detail links: {len(detail_map)}")
            total_found += len(detail_map)

            detail_items = sorted(detail_map.items(), key=lambda x: x[0])

            for idx, (detail_url, list_title) in enumerate(detail_items, 1):
                if detail_url in done_urls:
                    print(f"  [SKIP done] {idx}/{len(detail_items)} {detail_url}")
                    total_skipped += 1
                    continue

                if detail_url in current_run_seen:
                    print(f"  [SKIP duplicated in current run] {idx}/{len(detail_items)} {detail_url}")
                    total_skipped += 1
                    continue

                current_run_seen.add(detail_url)

                print(f"  [DETAIL] {idx}/{len(detail_items)} {detail_url}")

                row = await extract_detail_page(
                    page=page,
                    detail_url=detail_url,
                    list_title=list_title,
                    list_page=page_num,
                    delay_ms=args.delay_ms,
                )

                append_row(output_csv, row)
                total_appended += 1

                # 成功处理后加入 done，避免同一次运行后续页重复写入
                if row.get("status") in ("ok", "no_file_url") or row.get("file_url"):
                    done_urls.add(detail_url)

                if row["file_url"]:
                    print(f"    [APPEND ok] file: {row['file_url']}")
                else:
                    print(f"    [APPEND] no file url, status={row['status']}")

        await browser.close()

    print("\n========== DONE ==========")
    print(f"found detail links in this run: {total_found}")
    print(f"appended rows in this run: {total_appended}")
    print(f"skipped rows in this run: {total_skipped}")
    print(f"metadata saved to: {output_csv.resolve()}")


def parse_args():
    parser = argparse.ArgumentParser()

    parser.add_argument("--output", default=DEFAULT_OUTPUT_CSV, help="输出 CSV 文件名")
    parser.add_argument("--start-page", type=int, default=DEFAULT_START_PAGE, help="起始页，包含该页")
    parser.add_argument("--end-page", type=int, default=None, help="终止页，包含该页")
    parser.add_argument("--max-pages", type=int, default=None, help="从 start-page 开始扫描多少页；会覆盖 end-page")
    parser.add_argument("--delay-ms", type=int, default=DEFAULT_DELAY_MS, help="页面等待毫秒数")
    parser.add_argument("--headless", action="store_true", help="后台无界面运行；不加则弹出浏览器窗口")
    parser.add_argument("--reset", action="store_true", help="删除已有 output CSV，重新开始")

    args = parser.parse_args()

    if args.max_pages is not None:
        if args.max_pages <= 0:
            raise ValueError("--max-pages 必须大于 0")
        args.end_page = args.start_page + args.max_pages - 1

    if args.end_page is None:
        args.end_page = DEFAULT_END_PAGE

    if args.start_page <= 0:
        raise ValueError("--start-page 必须大于 0")

    if args.end_page < args.start_page:
        raise ValueError("--end-page 不能小于 --start-page")

    return args


if __name__ == "__main__":
    asyncio.run(run(parse_args()))
