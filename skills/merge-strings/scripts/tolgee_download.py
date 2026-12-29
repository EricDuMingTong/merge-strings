#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 Tolgee 按 Tag 下载 Android XML 翻译包并解压到工程根目录。

用法：
  python tolgee_download.py --url "<回稿网址>" [--tag TAG]... [--root <工程根目录>]

回稿网址示例：
  http://172.30.1.55:8091/projects/166/translations?filters=%7B%22filterTag%22%3A%5B%222026_12_01%22%5D%7D

流程：
  1. 从网址解析项目号与 filterTag（网址未带 tag 时通过 --tag 传入，可多个）；
  2. 读取同目录的 tolgee_key.txt（个人 API Key，仅此来源，不读环境变量）；
  3. 调用 Tolgee 导出接口（Android .xml / 已翻译、已审阅 / 全部语言 / Include tags）；
  4. 下载 zip 到工程根目录，清理同名旧目录后解压到 tolgee_<项目号>_<tag>（多 tag 以 + 连接）。

退出码：0 = 成功；1 = 失败（输出 [失败原因] E_TOLGEE_*: 原因）。
"""

import argparse
import io
import json
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

DEFAULT_KEY_FILE = Path(__file__).resolve().parent / "tolgee_key.txt"
TOKEN_APPLY_URL = "http://172.30.1.55:8091/account/personal-access-tokens"
IGNORE_PATTERNS = ["/tolgee_*/", "/tolgee_*.zip", "**/tolgee_key.txt"]


def find_project_root(start=None):
    """从当前工作目录向上查找含 .git 的工程根；找不到则退回起始目录。"""
    cur = Path(start or Path.cwd()).expanduser().resolve()
    for p in [cur, *cur.parents]:
        if (p / ".git").exists():
            return p
    return cur


EXPORT_STATES = ["TRANSLATED", "REVIEWED"]
EXPORT_FORMAT = "ANDROID_XML"
TIMEOUT = 60


class DownloadError(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code
        self.reason = reason


def fail(code, reason):
    raise DownloadError(code, reason)


def utf8_stdout():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def normalize_tag_value(value):
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                inner = json.loads(s)
            except ValueError:
                inner = None
            if isinstance(inner, list):
                return normalize_tag_value(inner)
        return [seg.strip() for seg in s.split(",") if seg.strip()]
    return []


def parse_tolgee_url(url):
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        fail("E_TOLGEE_URL_INVALID",
             f"回稿网址格式不正确：{url}（需为 http/https 开头的完整网址）")
    m = re.search(r"/projects/(\d+)(?:/|$)", parsed.path)
    if not m:
        fail("E_TOLGEE_URL_INVALID",
             f"无法从网址解析项目号：{url}（应包含 /projects/<项目号>/）")
    project_id = m.group(1)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    tags = []
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    for raw in qs.get("filters", []) + qs.get("filter", []):
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            tags.extend(normalize_tag_value(obj.get("filterTag")))
    for raw in qs.get("filterTag", []):
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            obj = raw
        tags.extend(normalize_tag_value(obj))
    return base_url, project_id, sorted(set(tags))


def ensure_gitignore(root, key_file):
    """确保仓库根目录 .gitignore 忽略个人 Key 文件与下载产物，返回本次补充的条目。"""
    if not (root / ".git").exists():
        return []
    try:
        key_rel = key_file.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        key_rel = None
    entries = ([key_rel] if key_rel else []) + IGNORE_PATTERNS
    gitignore = root / ".gitignore"
    try:
        if gitignore.exists():
            # newline="" 保留原始换行风格，避免写回时整文件变换行
            with gitignore.open("r", encoding="utf-8", newline="") as f:
                text = f.read()
        else:
            text = ""
    except OSError as e:
        fail("E_TOLGEE_IO", f"读取 .gitignore 失败：{gitignore}（{e}）")
    existing = {line.strip() for line in text.splitlines()}
    missing = [e for e in entries if e not in existing]
    if not missing:
        return []
    nl = "\r\n" if "\r\n" in text else "\n"
    if text and not text.endswith(("\n", "\r")):
        text += nl
    text += nl.join(missing) + nl
    try:
        gitignore.write_text(text, encoding="utf-8", newline="")
    except OSError as e:
        fail("E_TOLGEE_IO", f"写入 .gitignore 失败：{gitignore}（{e}）")
    return missing


def read_api_key(key_file):
    if not key_file.is_file():
        # 主动创建空文件，方便用户直接把 Key 粘贴进去（gitignore 已忽略该路径）
        created = False
        try:
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_text("", encoding="utf-8")
            created = True
        except OSError:
            pass
        hint = "已创建空文件，" if created else ""
        fail("E_TOLGEE_KEY_MISSING",
             f"未找到 Tolgee 个人 API Key 文件：{key_file}。{hint}"
             f"请前往 {TOKEN_APPLY_URL} 申请个人 API Key，"
             f"将单行 Key（tgpat_xxx）保存到该文件后重新执行。")
    try:
        raw = key_file.read_text(encoding="utf-8-sig")
    except OSError as e:
        fail("E_TOLGEE_KEY_MISSING",
             f"读取 API Key 文件失败：{key_file}（{e}）。"
             f"请确认文件可读且内容为单行 Key（tgpat_xxx）。")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        fail("E_TOLGEE_KEY_MISSING",
             f"API Key 文件为空：{key_file}。"
             f"请前往 {TOKEN_APPLY_URL} 申请个人 API Key，"
             f"将单行 Key（tgpat_xxx）保存到该文件后重新执行。")
    if len(lines) > 1:
        fail("E_TOLGEE_KEY_INVALID",
             f"API Key 文件应只保存一行 Key，当前包含 {len(lines)} 行：{key_file}")
    return lines[0]


def parse_error_body(raw):
    try:
        d = json.loads(raw.decode("utf-8"))
    except Exception:
        return "", ""
    if not isinstance(d, dict):
        return "", ""
    code = d.get("code") or d.get("error") or ""
    msg = d.get("message") or d.get("params") or ""
    if isinstance(msg, list):
        msg = ", ".join(str(x) for x in msg)
    return str(code), str(msg)


def api_request(base_url, api_key, method, path, query=None, body=None):
    url = base_url.rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode(query, doseq=True)
    headers = {"X-API-Key": api_key, "Accept": "application/json, */*"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        err_code, err_msg = parse_error_body(raw)
        if e.code in (401, 403):
            fail("E_TOLGEE_AUTH_FAILED",
                 f"Tolgee 鉴权失败（HTTP {e.code}）：请检查 {DEFAULT_KEY_FILE} 中的 API Key "
                 f"是否有效，并确认具备 projects.read / keys.read / translations.read 及导出权限。")
        if e.code == 400 and err_code == "no_exported_result":
            fail("E_TOLGEE_EXPORT_EMPTY",
                 "Tolgee 导出结果为空：指定的 Tag 下没有符合「已翻译、已审阅」状态的译文，"
                 "请确认 Tag 是否正确或译文是否已审阅。")
        if e.code == 404:
            fail("E_TOLGEE_NOT_FOUND",
                 f"Tolgee 接口或项目不存在（HTTP 404，{path}）。请核对网址中的项目号。")
        detail = f"{err_code}: {err_msg}" if (err_code or err_msg) else raw[:200].decode("utf-8", "replace")
        fail("E_TOLGEE_HTTP_ERROR", f"Tolgee 请求失败（HTTP {e.code}，{path}）：{detail}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        fail("E_TOLGEE_NETWORK",
             f"无法连接 Tolgee 服务（{base_url}）：{e}。请确认当前环境可访问内网翻译平台。")


def list_tag_names(base_url, api_key, project_id):
    names = set()
    page = 0
    while True:
        _, _, b = api_request(base_url, api_key, "GET",
                               f"/v2/projects/{project_id}/tags",
                               query={"size": 1000, "page": page})
        d = json.loads(b)
        for item in d.get("_embedded", {}).get("tags", []):
            name = item.get("name")
            if name is not None:
                names.add(name)
        page_info = d.get("page") or {}
        total_pages = page_info.get("totalPages")
        if not total_pages or page + 1 >= total_pages:
            break
        page += 1
    return names


def list_languages(base_url, api_key, project_id):
    _, _, b = api_request(base_url, api_key, "GET",
                          f"/v2/projects/{project_id}/languages",
                          query={"size": 1000})
    d = json.loads(b)
    tags = [lang["tag"] for lang in d.get("_embedded", {}).get("languages", [])
            if lang.get("tag")]
    if not tags:
        fail("E_TOLGEE_HTTP_ERROR", f"项目 {project_id} 未返回任何语言，无法导出。")
    return tags


def download_export(base_url, api_key, project_id, tags, languages):
    payload = {
        "format": EXPORT_FORMAT,
        "filterState": EXPORT_STATES,
        "languages": languages,
        "structureDelimiter": "",
        "filterNamespace": [],
        "tagFilterMode": "INCLUDE",
        "tags": tags,
        "zip": True,
        "supportArrays": False,
        "messageFormat": "ICU",
        "escapeHtml": False,
    }
    _, headers, b = api_request(base_url, api_key, "POST",
                                f"/v2/projects/{project_id}/export",
                                body=payload)
    if not zipfile.is_zipfile(io.BytesIO(b)):
        ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
        fail("E_TOLGEE_ZIP_INVALID",
             f"Tolgee 导出返回的不是 zip（Content-Type: {ctype}）："
             f"{b[:200].decode('utf-8', 'replace')}")
    return b


def validate_zip_contents(data):
    """先在内存里校验 zip 内容，校验通过才允许落盘 / 解压。"""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        infos = zf.infolist()
        if not infos:
            fail("E_TOLGEE_ZIP_INVALID", "导出 zip 为空，未解压。")
        has_values = False
        for info in infos:
            name = info.filename.replace("\\", "/")
            if (name.startswith("/") or re.match(r"^[A-Za-z]:", name)
                    or ".." in name.split("/")):
                fail("E_TOLGEE_ZIP_INVALID", f"导出 zip 包含非法路径：{info.filename}")
            if re.match(r"^values[^/]*/.+\.xml$", name):
                has_values = True
        if not has_values:
            fail("E_TOLGEE_ZIP_INVALID",
                 "导出 zip 中没有 values-xx/*.xml 翻译文件，未解压。")


def extract_zip(data, target_dir):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if target_dir.exists():
                if target_dir.is_dir():
                    shutil.rmtree(target_dir)
                else:
                    target_dir.unlink()
            target_dir.mkdir(parents=True, exist_ok=True)
            zf.extractall(target_dir)
    except OSError as e:
        fail("E_TOLGEE_IO", f"清理解压目录或解压失败：{target_dir}（{e}）")


def inspect_extracted(target_dir):
    folders = sorted(p for p in target_dir.iterdir()
                     if p.is_dir() and p.name.startswith("values"))
    xml_files = sorted(target_dir.rglob("*.xml"))
    keys = set()
    for p in xml_files:
        try:
            root = ET.parse(p).getroot()
        except ET.ParseError:
            continue
        for el in root:
            name = el.get("name")
            if name:
                keys.add(name)
    return folders, xml_files, keys


def main():
    utf8_stdout()
    parser = argparse.ArgumentParser(
        description="从 Tolgee 按 Tag 下载 Android XML 翻译包并解压到工程根目录")
    parser.add_argument("--url", required=True,
                        help="Tolgee 回稿网址（含 /projects/<id>/，可含 filters=...filterTag...）")
    parser.add_argument("--tag", action="append", default=[],
                        help="Tag，可重复传入；网址已携带 filterTag 时可不传")
    parser.add_argument("--root", default=None,
                        help="工程根目录（默认从当前工作目录向上查找 git 根）")
    parser.add_argument("--api-key-file", default=str(DEFAULT_KEY_FILE),
                        help="API Key 文件路径（默认与本脚本同目录的 tolgee_key.txt）")
    args = parser.parse_args()

    try:
        base_url, project_id, url_tags = parse_tolgee_url(args.url)
        cli_tags = []
        for raw in args.tag:
            cli_tags.extend(normalize_tag_value(raw))
        cli_tags = sorted(set(cli_tags))
        if url_tags and cli_tags and url_tags != cli_tags:
            fail("E_TOLGEE_TAG_CONFLICT",
                 f"网址携带的 Tag {url_tags} 与命令行 --tag {cli_tags} 不一致，请只保留一种来源。")
        tags = cli_tags or url_tags
        if not tags:
            fail("E_TOLGEE_TAG_MISSING",
                 "回稿网址未携带 filterTag，请向用户询问 Tag 后通过 --tag 传入（可多个）。")

        key_file = Path(args.api_key_file).expanduser().resolve()
        root = Path(args.root).expanduser().resolve() if args.root else find_project_root()
        if not root.is_dir():
            fail("E_TOLGEE_ROOT_INVALID", f"工程根目录不存在或不是目录：{root}")
        added_ignore = ensure_gitignore(root, key_file)
        if added_ignore:
            sys.stdout.write(f"[gitignore] 已向 {root / '.gitignore'} 补充忽略项："
                             + ", ".join(added_ignore) + "\n")
        api_key = read_api_key(key_file)

        existing_tags = list_tag_names(base_url, api_key, project_id)
        missing_tags = [t for t in tags if t not in existing_tags]
        if missing_tags:
            fail("E_TOLGEE_TAG_NOT_FOUND",
                 f"项目 {project_id} 中不存在 Tag：{', '.join(missing_tags)}。请核对 Tag 名称。")

        languages = list_languages(base_url, api_key, project_id)
        data = download_export(base_url, api_key, project_id, tags, languages)

        safe_tags = [re.sub(r"[^A-Za-z0-9._+-]", "_", t) for t in tags]
        dir_name = f"tolgee_{project_id}_" + "+".join(safe_tags)
        zip_path = root / f"{dir_name}.zip"
        target_dir = root / dir_name

        # 先校验内容再落盘，校验失败不留坏 zip
        validate_zip_contents(data)
        try:
            zip_path.write_bytes(data)
        except OSError as e:
            fail("E_TOLGEE_IO", f"保存导出 zip 失败：{zip_path}（{e}）")
        extract_zip(data, target_dir)

        folders, xml_files, keys = inspect_extracted(target_dir)
        lines = [
            "====== Tolgee 翻译包下载结果 ======",
            f"项目: {project_id}",
            f"Tag: {', '.join(tags)}",
            f"Zip: {zip_path}",
            f"解压目录: {target_dir}",
            f"语言文件夹: {len(folders)} 个；XML 文件: {len(xml_files)} 个；Key: {len(keys)} 个",
        ]
        if keys and len(keys) <= 10:
            lines.append("Key 列表: " + ", ".join(sorted(keys)))
        sys.stdout.write("\n".join(lines) + "\n")
    except DownloadError as e:
        sys.stdout.write(f"[失败原因] {e.code}: {e.reason}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()