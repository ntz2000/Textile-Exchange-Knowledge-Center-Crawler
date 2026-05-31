# collect_metadata_append_overnight.py
# 过夜稳定版：分段扫描 Textile Exchange Knowledge Center，并追加写入 metadata.csv
#
# 你的目标命令：
#   python collect_metadata_append_overnight.py --start-page 21 --end-page 50 --delay-ms 10000 --headless
#
# 特点：
#   1. 支持 start-page / end-page 分段跑
#   2. 每处理完一个详情页就立刻 append 到 metadata.csv，中途断了也不丢
#   3. 自动读取已有 metadata.csv，跳过已成功采集过的 detail_url
#   4. 默认遇到限流/超时会无限等待重试，等待间隔最高 20 分钟
#   5. 额外写 page_log.csv，记录每页是否完成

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
DEFAULT_PAGE_LOG_CSV = "page_log.csv"
DEFAULT_START_PAGE = 1
DEFAULT_END_PAGE = 50
DEFAULT_DELAY_MS = 10000
DEFAULT_GOTO_TIMEOUT_MS = 60000
DEFAULT_MAX_GOTO_RETRIES = 0  # 0 表示无限重试
DEFAULT_RETRY_WAITS_MINUTES = "0.5,1,3,5,10,20"

TEMPORARY_STATUS_CODES = {403, 408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}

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

PAGE_LOG_FIELDNAMES = [
    "page_num",
    "list_url",
    "found_count",
    "appended_count",
    "skipped_count",
    "status",
    "error",
    "started_at",
    "finished_at",
]


class TemporaryHTTPError(Exception):
    pass


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def clean_text(s: str) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", s).strip()


def parse_retry_waits_minutes(value: str):
    waits = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            x = float(item)
            if x >= 0:
                waits.append(x)
        except ValueError:
            pass
    if not waits:
        waits = [0.5, 1, 3, 5, 10, 20]
    return waits


def get_retry_wait_seconds(attempt: int, waits_minutes):
    idx = min(attempt - 1, len(waits_minutes) - 1)
    return int(waits_minutes[idx] * 60)


def is_detail_url(url: str) -> bool:
    """
    只要 URL 结构是 /knowledge-center/<resource_type>/<slug>/，就先收进清单。
    这样可以覆盖 documents / reports / webinar-archives / video-series 等页面。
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

    parts = [x for x in p.path.strip("/").split("/") if x]
    if len(parts) < 3:
        return False
    if parts[0] != "knowledge-center":
        return False

    blocked_second_parts = {
        "page", "tag", "category", "topic", "standard",
        "materials", "audience", "language", "access",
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
    name = Path(urlparse(url).path).name
    return Path(name).suffix.lower()


def guess_filename_from_url(url: str) -> str:
    return Path(urlparse(url).path).name


def safe_join_tags(tags):
    out = []
    seen = set()
    for t in tags:
        t = clean_text(t)
        if not t:
            continue
        k = t.lower()
        if k not in seen:
            seen.add(k)
            out.append(t)
    return " | ".join(out)


def make_list_url(page_num: int) -> str:
    if page_num <= 1:
        return BASE_URL
    return f"{BASE_URL}?sf_paged={page_num}"


def ensure_csv(path: Path, fieldnames, reset: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if reset and path.exists():
        path.unlink()
    if (not path.exists()) or path.stat().st_size == 0:
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()


def load_existing_done_urls(output_csv: Path):
    """
    status=error 不算完成，下次会重试。
    status=ok / no_file_url / 有 file_url 都算完成。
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
                if detail_url and (file_url or status in ("ok", "no_file_url")):
                    done.add(detail_url)
    except Exception as e:
        print(f"[WARN] 读取已有 CSV 失败，将不跳过旧 URL：{e}")
    return done


def append_csv_row(path: Path, fieldnames, row: dict):
    safe_row = {key: row.get(key, "") for key in fieldnames}
    with path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writerow(safe_row)
        f.flush()
        os.fsync(f.fileno())


async def safe_goto(page, url: str, args, label: str = ""):
    """
    过夜版 goto：
    - 默认无限重试
    - 遇到 403/429/5xx 或 timeout 会等待后重试
    - 等待间隔逐步增加，最高默认 20 分钟
    """
    attempt = 0
    last_error = ""

    while True:
        attempt += 1
        try:
            response = await page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=args.goto_timeout_ms,
            )
            if response is not None and response.status in TEMPORARY_STATUS_CODES:
                raise TemporaryHTTPError(f"temporary http status={response.status}")
            return True, ""

        except Exception as e:
            last_error = repr(e)
            if args.max_goto_retries > 0 and attempt >= args.max_goto_retries:
                print(f"  [ERROR] goto failed and reached max retries: {url} | {last_error}")
                return False, last_error

            wait_seconds = get_retry_wait_seconds(attempt, args.retry_waits_minutes)
            if args.max_goto_retries == 0:
                retry_info = f"attempt={attempt}/unlimited"
            else:
                retry_info = f"attempt={attempt}/{args.max_goto_retries}"

            prefix = f"  [WAIT-GOTO] {label} " if label else "  [WAIT-GOTO] "
            next_time = datetime.fromtimestamp(datetime.now().timestamp() + wait_seconds).strftime("%Y-%m-%d %H:%M:%S")
            print(f"{prefix}{retry_info} failed: {url}")
            print(f"    error: {last_error}")
            print(f"    wait {wait_seconds}s, next retry at about {next_time}")
            await asyncio.sleep(wait_seconds)


async def get_all_links(page):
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


async def collect_detail_links_from_list_page(page, list_url: str, page_num: int, args):
    ok, err = await safe_goto(page, list_url, args=args, label=f"list page {page_num}")
    if not ok:
        print(f"  [ERROR] list page goto failed: {err}")
        return {}, err

    await page.wait_for_timeout(args.delay_ms)
    links = await get_all_links(page)

    detail_map = {}
    for item in links:
        text = item["text"]
        href = item["href"]
        if not is_detail_url(href):
            continue
        old = detail_map.get(href, "")
        lower_text = text.lower()
        if not old:
            detail_map[href] = text
        elif lower_text not in ("download", "download file", "read more"):
            if len(text) > len(old):
                detail_map[href] = text
    return detail_map, ""


async def extract_detail_page(page, detail_url: str, list_title: str, list_page: int, args):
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
        "collected_at": now_str(),
    }

    try:
        ok, err = await safe_goto(page, detail_url, args=args, label=f"detail page {list_page}")
        if not ok:
            row["status"] = "error"
            row["error"] = "detail page goto failed: " + err
            return row

        await page.wait_for_timeout(args.delay_ms)

        try:
            h1 = await page.locator("h1").first.inner_text(timeout=8000)
            h1 = clean_text(h1)
            if h1:
                row["title"] = h1
        except Exception:
            pass

        links = await get_all_links(page)

        tag_candidates = []
        for item in links:
            text = clean_text(item["text"])
            href = item["href"]
            if not text:
                continue
            if "knowledge-center" in href and not is_detail_url(href):
                if len(text) <= 80 and text.lower() not in ("download", "download file"):
                    tag_candidates.append(text)
        row["tags"] = safe_join_tags(tag_candidates)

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
    page_log_csv = Path(args.page_log)

    ensure_csv(output_csv, FIELDNAMES, reset=args.reset)
    ensure_csv(page_log_csv, PAGE_LOG_FIELDNAMES, reset=args.reset_page_log or args.reset)

    done_urls = load_existing_done_urls(output_csv)

    print(f"[INFO] 已有成功记录 detail_url 数量：{len(done_urls)}")
    print(f"[INFO] 本次扫描页码范围：{args.start_page} - {args.end_page}")
    print(f"[INFO] 输出 CSV：{output_csv.resolve()}")
    print(f"[INFO] 页面日志：{page_log_csv.resolve()}")
    print(f"[INFO] goto timeout：{args.goto_timeout_ms} ms")
    print(f"[INFO] max goto retries：{'unlimited' if args.max_goto_retries == 0 else args.max_goto_retries}")
    print(f"[INFO] retry waits minutes：{args.retry_waits_minutes_raw}")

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
            page_started_at = now_str()
            print(f"\n[LIST] page={page_num} url={list_url}")

            page_found = 0
            page_appended = 0
            page_skipped = 0
            page_status = "ok"
            page_error = ""

            try:
                detail_map, list_err = await collect_detail_links_from_list_page(
                    page=page,
                    list_url=list_url,
                    page_num=page_num,
                    args=args,
                )
                if list_err:
                    page_status = "error"
                    page_error = list_err

                print(f"  found detail links: {len(detail_map)}")
                page_found = len(detail_map)
                total_found += len(detail_map)

                detail_items = sorted(detail_map.items(), key=lambda x: x[0])
                for idx, (detail_url, list_title) in enumerate(detail_items, 1):
                    if detail_url in done_urls:
                        print(f"  [SKIP done] {idx}/{len(detail_items)} {detail_url}")
                        page_skipped += 1
                        total_skipped += 1
                        continue

                    if detail_url in current_run_seen:
                        print(f"  [SKIP duplicated in current run] {idx}/{len(detail_items)} {detail_url}")
                        page_skipped += 1
                        total_skipped += 1
                        continue

                    current_run_seen.add(detail_url)
                    print(f"  [DETAIL] {idx}/{len(detail_items)} {detail_url}")

                    row = await extract_detail_page(
                        page=page,
                        detail_url=detail_url,
                        list_title=list_title,
                        list_page=page_num,
                        args=args,
                    )
                    append_csv_row(output_csv, FIELDNAMES, row)
                    page_appended += 1
                    total_appended += 1

                    if row.get("status") in ("ok", "no_file_url") or row.get("file_url"):
                        done_urls.add(detail_url)

                    if row["file_url"]:
                        print(f"    [APPEND ok] file: {row['file_url']}")
                    else:
                        print(f"    [APPEND] no file url, status={row['status']}")

            except KeyboardInterrupt:
                print("\n[INTERRUPT] 用户中断。已经 append 的 metadata 不会丢。")
                raise
            except Exception as e:
                page_status = "error"
                page_error = repr(e)
                print(f"  [ERROR] page={page_num} failed: {page_error}")
            finally:
                append_csv_row(
                    page_log_csv,
                    PAGE_LOG_FIELDNAMES,
                    {
                        "page_num": page_num,
                        "list_url": list_url,
                        "found_count": page_found,
                        "appended_count": page_appended,
                        "skipped_count": page_skipped,
                        "status": page_status,
                        "error": page_error,
                        "started_at": page_started_at,
                        "finished_at": now_str(),
                    },
                )

        await browser.close()

    print("\n========== DONE ==========")
    print(f"found detail links in this run: {total_found}")
    print(f"appended rows in this run: {total_appended}")
    print(f"skipped rows in this run: {total_skipped}")
    print(f"metadata saved to: {output_csv.resolve()}")
    print(f"page log saved to: {page_log_csv.resolve()}")


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default=DEFAULT_OUTPUT_CSV, help="输出 CSV 文件名")
    parser.add_argument("--page-log", default=DEFAULT_PAGE_LOG_CSV, help="页面级日志 CSV 文件名")

    parser.add_argument("--start-page", type=int, default=DEFAULT_START_PAGE, help="起始页，包含该页")
    parser.add_argument("--end-page", type=int, default=None, help="终止页，包含该页")
    parser.add_argument("--max-pages", type=int, default=None, help="从 start-page 开始扫描多少页；会覆盖 end-page")

    parser.add_argument("--delay-ms", type=int, default=DEFAULT_DELAY_MS, help="页面打开后额外等待毫秒数")
    parser.add_argument("--goto-timeout-ms", type=int, default=DEFAULT_GOTO_TIMEOUT_MS, help="单次 page.goto 超时时间")
    parser.add_argument("--max-goto-retries", type=int, default=DEFAULT_MAX_GOTO_RETRIES, help="page.goto 最大重试次数；0 表示无限重试")
    parser.add_argument("--retry-waits-minutes", default=DEFAULT_RETRY_WAITS_MINUTES, help="失败后的等待间隔，单位分钟，逗号分隔；超过最后一个值后重复最后一个值")

    parser.add_argument("--headless", action="store_true", help="后台无界面运行；Linux 服务器建议加")
    parser.add_argument("--reset", action="store_true", help="删除已有 output CSV 和 page_log，重新开始")
    parser.add_argument("--reset-page-log", action="store_true", help="只重置 page_log.csv，不删除 metadata.csv")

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
    if args.max_goto_retries < 0:
        raise ValueError("--max-goto-retries 不能小于 0")

    args.retry_waits_minutes_raw = args.retry_waits_minutes
    args.retry_waits_minutes = parse_retry_waits_minutes(args.retry_waits_minutes)
    return args


if __name__ == "__main__":
    asyncio.run(run(parse_args()))
