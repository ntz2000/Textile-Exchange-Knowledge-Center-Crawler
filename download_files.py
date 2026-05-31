# download_files.py
# Robust version:
# 1. 根据 metadata.csv 批量下载文件
# 2. 下载到项目根目录下的 textile_exchange_downloads 文件夹
# 3. 支持 .part 临时文件，避免半截文件被当成完整文件
# 4. 支持 HTTP Range 断点续传
# 5. 遇到 403 / 408 / 425 / 429 / 5xx / 网络超时，会等待后重试
# 6. 每个文件下载完成后立即追加写入 download_log.csv
#
# 安装：
#   pip install requests
#
# 常用运行：
#   python download_files.py
#
# 下载全部：
#   python download_files.py --all
#
# 只看会下载哪些，不真正下载：
#   python download_files.py --dry-run
#
# 更慢一点，降低限流概率：
#   python download_files.py --all --delay 5
#
# 自定义输出目录：
#   python download_files.py --output textile_exchange_downloads
#
# 注意：
#   --max-retries 0 表示无限重试，适合夜间长时间运行。
#   如果你不想无限重试，可以设置：
#   python download_files.py --max-retries 5

import argparse
import csv
import hashlib
import os
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, unquote

import requests
from requests.exceptions import Timeout, ConnectionError, ChunkedEncodingError, RequestException


DEFAULT_METADATA = "metadata.csv"
DEFAULT_OUTPUT_DIR = "textile_exchange_downloads"
DEFAULT_LOG_NAME = "download_log.csv"

TEMPORARY_STATUS_CODES = {
    403, 408, 425, 429,
    500, 502, 503, 504,
    520, 521, 522, 523, 524,
}

DEFAULT_RETRY_WAITS_MINUTES = "1,3,5,10,20"

# 默认只下载对“认证审核知识库”更有价值的文件。
# 如果你想全部下载，运行：python download_files.py --all
INCLUDE_KEYWORDS = [
    # general
    "standard", "standards", "certification", "certified",
    "claim", "claims", "label", "labeling", "labelling",
    "policy", "policies", "guide", "guidance", "template",
    "procedure", "procedures", "protocol", "manual",
    "scope", "eligibility", "criteria", "requirement", "requirements",
    "accreditation", "assurance", "calibration", "banned entities",
    "transaction certificate", "scope certificate", "chain of custody",
    "audit", "auditor", "inspection",

    # Textile Exchange standard names / abbreviations
    "materials matter", "content claim", "global recycled",
    "recycled claim", "organic content",
    "responsible wool", "responsible down",
    "responsible mohair", "responsible alpaca",
    "grs", "rcs", "ocs", "rws", "rds", "rms", "ras", "ccs",

    # document codes often used by Textile Exchange
    "te-txl", "te-mm", "stn", "pol", "gui", "tem", "log",
]

# 默认排除一些更像宣传 / 会议 / 市场分析的内容。
# 运行 --all 时不会使用这个排除规则。
EXCLUDE_KEYWORDS = [
    "webinar", "conference", "annual report", "market report",
    "materials market report", "benchmark report",
    "impact report", "newsletter", "press", "event",
]


class TemporaryDownloadError(Exception):
    """临时错误：限流、网络波动、服务器错误等，可等待后重试。"""
    def __init__(self, message, retry_after_seconds=None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class PermanentDownloadError(Exception):
    """永久错误：例如 404、没有 URL 等，不建议无限重试。"""
    pass


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def clean_text(s):
    if not s:
        return ""
    return re.sub(r"\s+", " ", str(s)).strip()


def safe_filename(name):
    name = unquote(name or "")
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        name = "downloaded_file"
    return name[:180]


def get_ext_from_url(url):
    path = urlparse(url).path
    suffix = Path(path).suffix
    return suffix.lower()


def get_filename_from_url(url):
    path = urlparse(url).path
    name = Path(path).name
    return safe_filename(name)


def filename_from_content_disposition(value):
    """
    简单解析 Content-Disposition 里的 filename。
    这个函数保留，但默认文件名主要根据 metadata / url 生成，
    这样断点续传时文件名稳定。
    """
    if not value:
        return ""

    m = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", value, flags=re.I)
    if m:
        return safe_filename(m.group(1))

    m = re.search(r'filename\s*=\s*"([^"]+)"', value, flags=re.I)
    if m:
        return safe_filename(m.group(1))

    m = re.search(r"filename\s*=\s*([^;]+)", value, flags=re.I)
    if m:
        return safe_filename(m.group(1).strip())

    return ""


def make_filename(row):
    """
    为了支持稳定断点续传，这里不依赖 response header。
    优先级：
      1. metadata.csv 里的 file_name_from_url
      2. URL 末尾文件名
      3. title + ext
    """
    url = clean_text(row.get("file_url", ""))

    name = clean_text(row.get("file_name_from_url", ""))
    if name:
        return safe_filename(name)

    name = get_filename_from_url(url)
    if name and "." in name:
        return safe_filename(name)

    title = clean_text(row.get("title", "downloaded_file"))
    ext = clean_text(row.get("file_ext", "")) or get_ext_from_url(url) or ".bin"
    return safe_filename(title + ext)


def short_hash(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:8]


def unique_path_if_needed(path, url):
    """
    如果文件名冲突，可以给文件名加 URL hash。
    这里主要用于同名但不同 URL 的情况。
    """
    if not path.exists() and not Path(str(path) + ".part").exists():
        return path

    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    h = short_hash(url)
    return parent / f"{stem}_{h}{suffix}"


def row_text_for_filter(row):
    return " ".join([
        row.get("title", ""),
        row.get("detail_url", ""),
        row.get("file_url", ""),
        row.get("file_name_from_url", ""),
        row.get("tags", ""),
    ]).lower()


def should_download(row, download_all=False):
    file_url = clean_text(row.get("file_url", ""))
    if not file_url:
        return False, "no_file_url"

    if download_all:
        return True, "all"

    text = row_text_for_filter(row)

    for kw in EXCLUDE_KEYWORDS:
        if kw.lower() in text:
            return False, f"excluded:{kw}"

    for kw in INCLUDE_KEYWORDS:
        if kw.lower() in text:
            return True, f"included:{kw}"

    return False, "not_matched"


def parse_retry_after(value):
    """
    解析 Retry-After。
    可能是秒数，也可能是 HTTP 日期。
    """
    if not value:
        return None

    value = value.strip()

    if value.isdigit():
        return max(0, int(value))

    try:
        dt = parsedate_to_datetime(value)
        seconds = int((dt - datetime.now(dt.tzinfo)).total_seconds())
        return max(0, seconds)
    except Exception:
        return None


def parse_wait_minutes(value):
    result = []
    for item in str(value).split(","):
        item = item.strip()
        if not item:
            continue
        try:
            result.append(float(item))
        except ValueError:
            pass

    if not result:
        result = [1, 3, 5, 10, 20]

    return result


def build_headers(row, resume_from=0):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Connection": "keep-alive",
        "Referer": row.get("detail_url", "https://textileexchange.org/knowledge-center/"),
    }

    if resume_from > 0:
        headers["Range"] = f"bytes={resume_from}-"

    return headers


def read_metadata(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return list(reader)


def ensure_log_file(log_path):
    if log_path.exists():
        return

    fieldnames = [
        "time",
        "title",
        "url",
        "status",
        "reason",
        "path",
        "bytes",
        "attempts",
    ]

    with log_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()


def append_log(log_path, result):
    fieldnames = [
        "time",
        "title",
        "url",
        "status",
        "reason",
        "path",
        "bytes",
        "attempts",
    ]

    file_exists = log_path.exists()

    with log_path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(result)


def get_file_size(path):
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def download_one_once(session, row, output_dir, overwrite=False, timeout=120, use_hash_on_collision=False):
    """
    下载单个文件的一次尝试。

    支持：
      - .part 临时文件
      - Range 断点续传
      - 如果服务器不支持 Range，则自动从头重新下载
    """
    url = clean_text(row.get("file_url", ""))
    title = clean_text(row.get("title", ""))

    if not url:
        raise PermanentDownloadError("no_file_url")

    filename = make_filename(row)
    save_path = output_dir / filename

    if use_hash_on_collision:
        save_path = unique_path_if_needed(save_path, url)

    part_path = Path(str(save_path) + ".part")

    if overwrite:
        if save_path.exists():
            save_path.unlink()
        if part_path.exists():
            part_path.unlink()

    if save_path.exists() and not overwrite:
        return {
            "title": title,
            "url": url,
            "status": "skip",
            "reason": "exists",
            "path": str(save_path),
            "bytes": get_file_size(save_path),
        }

    resume_from = 0
    if part_path.exists():
        resume_from = get_file_size(part_path)

    headers = build_headers(row, resume_from=resume_from)

    try:
        response = session.get(
            url,
            headers=headers,
            stream=True,
            timeout=timeout,
            allow_redirects=True,
        )
    except (Timeout, ConnectionError, ChunkedEncodingError) as e:
        raise TemporaryDownloadError(f"network_error:{repr(e)}")
    except RequestException as e:
        raise TemporaryDownloadError(f"request_error:{repr(e)}")

    with response as r:
        status_code = r.status_code

        if status_code in TEMPORARY_STATUS_CODES:
            retry_after = parse_retry_after(r.headers.get("Retry-After", ""))
            raise TemporaryDownloadError(
                f"temporary_http_status:{status_code}",
                retry_after_seconds=retry_after,
            )

        if status_code == 404:
            raise PermanentDownloadError("http_status:404")

        if status_code == 416:
            # Range Not Satisfiable，通常说明本地 .part 文件大小不对。
            # 删除 .part，下次从头开始。
            if part_path.exists():
                part_path.unlink()
            raise TemporaryDownloadError("http_status:416_range_not_satisfiable_deleted_part")

        try:
            r.raise_for_status()
        except RequestException as e:
            raise PermanentDownloadError(f"http_error:{repr(e)}")

        # 如果本地有 part，但是服务器没有返回 206，说明服务器不支持 Range 或忽略了 Range。
        # 为避免拼接出错，删除 part，从头写。
        if resume_from > 0 and status_code != 206:
            print("  server ignored Range; restart from 0")
            if part_path.exists():
                part_path.unlink()
            resume_from = 0

        if resume_from > 0 and status_code == 206:
            mode = "ab"
            print(f"  resume from {resume_from} bytes")
        else:
            mode = "wb"

        content_length_header = r.headers.get("Content-Length", "")
        try:
            content_length = int(content_length_header) if content_length_header else 0
        except ValueError:
            content_length = 0

        if status_code == 206:
            expected_total = resume_from + content_length if content_length > 0 else 0
        else:
            expected_total = content_length if content_length > 0 else 0

        total_written_this_time = 0

        try:
            with part_path.open(mode) as f:
                for chunk in r.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
                        total_written_this_time += len(chunk)
        except (Timeout, ConnectionError, ChunkedEncodingError) as e:
            raise TemporaryDownloadError(f"stream_network_error:{repr(e)}")
        except OSError as e:
            raise TemporaryDownloadError(f"file_write_error:{repr(e)}")

        current_size = get_file_size(part_path)

        # 如果服务器给了 Content-Length，则尽量校验总大小。
        if expected_total > 0 and current_size < expected_total:
            raise TemporaryDownloadError(
                f"incomplete_download:local={current_size},expected={expected_total}"
            )

        # 下载成功后再把 .part 改成正式文件。
        try:
            os.replace(part_path, save_path)
        except OSError as e:
            raise TemporaryDownloadError(f"rename_error:{repr(e)}")

        return {
            "title": title,
            "url": url,
            "status": "ok",
            "reason": "",
            "path": str(save_path),
            "bytes": get_file_size(save_path),
        }


def wait_before_retry(attempt, retry_waits_minutes, retry_after_seconds=None):
    """
    attempt 从 1 开始。
    如果服务器返回 Retry-After，则优先按服务器要求等待。
    否则使用自定义等待序列，例如 1,3,5,10,20 分钟。
    """
    if retry_after_seconds is not None and retry_after_seconds > 0:
        wait_seconds = retry_after_seconds
        print(f"  Retry-After detected, wait {wait_seconds} seconds")
    else:
        index = min(attempt - 1, len(retry_waits_minutes) - 1)
        wait_seconds = int(retry_waits_minutes[index] * 60)
        print(f"  wait {wait_seconds} seconds before retry")

    time.sleep(wait_seconds)


def download_one_with_retries(
    session,
    row,
    output_dir,
    overwrite=False,
    timeout=120,
    max_retries=0,
    retry_waits_minutes=None,
    use_hash_on_collision=False,
):
    """
    max_retries:
      0 表示无限重试
      >0 表示最多重试多少次
    """
    if retry_waits_minutes is None:
        retry_waits_minutes = [1, 3, 5, 10, 20]

    url = clean_text(row.get("file_url", ""))
    title = clean_text(row.get("title", ""))

    attempt = 0

    while True:
        attempt += 1

        try:
            result = download_one_once(
                session=session,
                row=row,
                output_dir=output_dir,
                overwrite=overwrite,
                timeout=timeout,
                use_hash_on_collision=use_hash_on_collision,
            )
            result["attempts"] = attempt
            return result

        except PermanentDownloadError as e:
            return {
                "title": title,
                "url": url,
                "status": "error",
                "reason": f"permanent:{str(e)}",
                "path": "",
                "bytes": 0,
                "attempts": attempt,
            }

        except TemporaryDownloadError as e:
            print(f"  temporary error: {str(e)}")

            if max_retries > 0 and attempt >= max_retries:
                return {
                    "title": title,
                    "url": url,
                    "status": "error",
                    "reason": f"temporary_failed_after_{attempt}_attempts:{str(e)}",
                    "path": "",
                    "bytes": 0,
                    "attempts": attempt,
                }

            wait_before_retry(
                attempt=attempt,
                retry_waits_minutes=retry_waits_minutes,
                retry_after_seconds=e.retry_after_seconds,
            )

        except KeyboardInterrupt:
            raise

        except Exception as e:
            print(f"  unknown temporary error: {repr(e)}")

            if max_retries > 0 and attempt >= max_retries:
                return {
                    "title": title,
                    "url": url,
                    "status": "error",
                    "reason": f"unknown_failed_after_{attempt}_attempts:{repr(e)}",
                    "path": "",
                    "bytes": 0,
                    "attempts": attempt,
                }

            wait_before_retry(
                attempt=attempt,
                retry_waits_minutes=retry_waits_minutes,
                retry_after_seconds=None,
            )


def select_rows(rows, download_all=False):
    selected = []
    skipped = []
    seen_urls = set()

    for row in rows:
        url = clean_text(row.get("file_url", ""))

        if url in seen_urls and url:
            skipped.append((row, "duplicated_url"))
            continue

        if url:
            seen_urls.add(url)

        ok, reason = should_download(row, download_all=download_all)

        if ok:
            selected.append((row, reason))
        else:
            skipped.append((row, reason))

    return selected, skipped


def main(args):
    metadata_path = Path(args.metadata)
    output_dir = Path(args.output)

    if args.log:
        log_path = Path(args.log)
    else:
        log_path = output_dir / DEFAULT_LOG_NAME

    if not metadata_path.exists():
        raise FileNotFoundError(
            f"找不到 metadata 文件：{metadata_path.resolve()}，请先运行采集脚本生成 metadata.csv"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ensure_log_file(log_path)

    rows = read_metadata(metadata_path)
    selected, skipped = select_rows(rows, download_all=args.all)

    print("========== Selection Summary ==========")
    print(f"metadata rows: {len(rows)}")
    print(f"selected for download: {len(selected)}")
    print(f"skipped: {len(skipped)}")
    print(f"download all mode: {args.all}")
    print(f"output dir: {output_dir.resolve()}")
    print(f"log path: {log_path.resolve()}")
    print(f"max retries: {'infinite' if args.max_retries == 0 else args.max_retries}")
    print(f"retry waits minutes: {args.retry_waits_minutes}")

    if args.dry_run:
        print("\n========== Dry Run: selected files ==========")
        for i, (row, reason) in enumerate(selected, 1):
            print(f"[{i}] {reason} | {row.get('title', '')} | {row.get('file_url', '')}")
        return

    retry_waits_minutes = parse_wait_minutes(args.retry_waits_minutes)

    session = requests.Session()

    ok_count = 0
    error_count = 0
    skip_count = 0

    print("\n========== Downloading ==========")

    try:
        for i, (row, reason) in enumerate(selected, 1):
            title = clean_text(row.get("title", ""))
            url = clean_text(row.get("file_url", ""))

            print(f"\n[{i}/{len(selected)}] {title}")
            print(f"  url: {url}")
            print(f"  selected reason: {reason}")

            result = download_one_with_retries(
                session=session,
                row=row,
                output_dir=output_dir,
                overwrite=args.overwrite,
                timeout=args.timeout,
                max_retries=args.max_retries,
                retry_waits_minutes=retry_waits_minutes,
                use_hash_on_collision=args.hash_filenames,
            )

            if result.get("reason", "") == "":
                result["reason"] = reason

            result_for_log = {
                "time": now_str(),
                "title": result.get("title", ""),
                "url": result.get("url", ""),
                "status": result.get("status", ""),
                "reason": result.get("reason", ""),
                "path": result.get("path", ""),
                "bytes": result.get("bytes", 0),
                "attempts": result.get("attempts", 0),
            }

            append_log(log_path, result_for_log)

            print(
                f"  result: {result_for_log['status']} | "
                f"{result_for_log['reason']} | "
                f"{result_for_log['path']} | "
                f"bytes={result_for_log['bytes']} | "
                f"attempts={result_for_log['attempts']}"
            )

            if result_for_log["status"] == "ok":
                ok_count += 1
            elif result_for_log["status"] == "skip":
                skip_count += 1
            else:
                error_count += 1

            if args.delay > 0:
                print(f"  sleep {args.delay} seconds")
                time.sleep(args.delay)

    except KeyboardInterrupt:
        print("\n========== STOPPED BY USER ==========")
        print("程序被手动停止。已经完成的文件会保留为正式文件。")
        print("正在下载但未完成的文件会保留为 .part，下次运行会尝试断点续传。")
        print(f"log saved to: {log_path.resolve()}")
        return

    print("\n========== DONE ==========")
    print(f"download ok: {ok_count}")
    print(f"download error: {error_count}")
    print(f"download skipped: {skip_count}")
    print(f"log saved to: {log_path.resolve()}")


def parse_args():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--metadata",
        default=DEFAULT_METADATA,
        help="metadata.csv 路径，默认 metadata.csv",
    )

    parser.add_argument(
        "--output",
        default=DEFAULT_OUTPUT_DIR,
        help=f"下载目录，默认 {DEFAULT_OUTPUT_DIR}",
    )

    parser.add_argument(
        "--log",
        default="",
        help="下载日志 CSV 路径。默认保存在输出目录下的 download_log.csv",
    )

    parser.add_argument(
        "--all",
        action="store_true",
        help="下载 metadata.csv 里所有有 file_url 的文件",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印会下载哪些文件，不真正下载",
    )

    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="允许覆盖已存在的完整文件，并重新下载",
    )

    parser.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="每个文件下载后的等待秒数，默认 2 秒",
    )

    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="单次请求超时时间，默认 120 秒",
    )

    parser.add_argument(
        "--max-retries",
        type=int,
        default=0,
        help="临时错误最大重试次数。0 表示无限重试，默认 0",
    )

    parser.add_argument(
        "--retry-waits-minutes",
        default=DEFAULT_RETRY_WAITS_MINUTES,
        help="临时错误后的等待分钟序列，默认 1,3,5,10,20",
    )

    parser.add_argument(
        "--hash-filenames",
        action="store_true",
        help="如果担心不同 URL 文件名相同，可以给冲突文件追加 URL hash",
    )

    return parser.parse_args()


if __name__ == "__main__":
    main(parse_args())