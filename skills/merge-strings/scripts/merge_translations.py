#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TranslateResMerger 的脚本实现（复刻自 Android Studio 插件 TranslateResHandler 的合并语义）。

把翻译包（translate-res）中各语言 values-xx/ 下的字符串资源，按 key 增量合并进
工程本地 res 目录：
  - 以工程默认 values/ 中定义的 key 为基准（translatable="false" 的 key 跳过）；
  - 只检查翻译包中出现过的 key；某语言缺该 key 且工程该语言也没有译文时才报告缺翻译；
  - 注释 / CDATA 中形如 <string ...> 的文本不参与提取与 key 判断；
  - 工程对应语言下没有该 key 时才追加，已有的默认不动（--update-existing 可覆盖更新）；
  - 语言文件夹 / 文件不存在则自动创建（nothing_string.xml 新建时规整为 strings.xml）。

失败反馈是硬性要求：任何失败都必须给出明确的 code + 中文原因，绝不静默失败。
退出码：0 = 全部成功；2 = 合并完成但存在空翻译/缺翻译等问题；1 = 失败（详见 errors）。

用法：
  python merge_translations.py --project-res <工程res路径> --translate-res <翻译包res路径>
                               [--dry-run] [--update-existing] [--report <报告json路径>]
"""

import argparse
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# 与插件 XmlConstants / ElementConstants 对齐
RES_TAGS = ("string-array", "string", "plurals", "array")  # string-array 必须在 string 之前
VALID_FILE_HINTS = ("strings", "nothing_string", "plurals", "arrays")
EXCLUDE_FILE_HINTS = ("donottranslate", "do_not_translate")
# 这些来源文件名在工程侧统一规整为 strings.xml（对齐插件 isNeedToRegularFile / rename 逻辑）
REGULARIZABLE_FILES = ("nothing_string.xml", "arrays.xml", "plurals.xml")

TAG_OPEN_RE = re.compile(
    r"<(" + "|".join(RES_TAGS) + r")(?=[\s/>])[^>]*?(/?)>", re.S
)
NAME_ATTR_RE = re.compile(r'name\s*=\s*"([^"]+)"')
# 仅用于对照/回归；热路径改走 preceding_comments，避免对每个条目前缀做灾难性回溯
TRAILING_COMMENT_RE = re.compile(r"(?:[ \t]*<!--.*?-->[ \t]*\r?\n?)+\s*$", re.S)
RESOURCES_OPEN_RE = re.compile(r"<resources\b[^>]*>", re.S)
# 注释 / CDATA 里可能出现形如 <string ...> 的文本，扫描前先等长掩码
NON_CODE_RE = re.compile(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>", re.S)
_TAG_END_RES = {
    tag: re.compile(r"<" + tag + r"(?=[\s/>])[^>]*?(/?)>|</" + tag + r"\s*>", re.S)
    for tag in RES_TAGS
}


class MergeError(Exception):
    def __init__(self, code, reason, file=None, line=None):
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.file = file
        self.line = line

    def to_dict(self):
        d = {"code": self.code, "reason": self.reason}
        if self.file:
            d["file"] = str(self.file)
        if self.line is not None:
            d["line"] = self.line
        return d


def is_valid_strings_file(name: str) -> bool:
    lower = name.lower()
    if not lower.endswith(".xml"):
        return False
    if any(h in lower for h in EXCLUDE_FILE_HINTS):
        return False
    return any(h in lower for h in VALID_FILE_HINTS)


def list_values_folders(res_dir: Path):
    return sorted(
        p.name for p in res_dir.iterdir()
        if p.is_dir() and p.name.startswith("values")
    )


def list_strings_files(values_dir: Path):
    if not values_dir.is_dir():
        return []
    return sorted(
        p for p in values_dir.iterdir()
        if p.is_file() and is_valid_strings_file(p.name)
    )


def mask_non_code(text: str) -> str:
    """把注释 / CDATA 内容替换为等长空白（保留换行），掩码与原文偏移量一一对应。"""
    return NON_CODE_RE.sub(
        lambda m: "".join(c if c == "\n" else " " for c in m.group(0)), text)


def resources_open_tag(text: str, masked: str) -> str:
    """取 <resources> 开标签原文（在掩码上定位，避免命中注释里的假标签）。"""
    m = RESOURCES_OPEN_RE.search(masked)
    return text[m.start():m.end()] if m else "<resources>"


def read_text(path: Path) -> str:
    try:
        # newline="" 保留原始 \r\n / \n，否则读入即被通用换行转换，写回会整文件变换行
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return f.read()
    except UnicodeDecodeError as e:
        raise MergeError(
            "E_ENCODING",
            f"文件不是 UTF-8 编码：{path}（{e}）。请把该文件转成 UTF-8 后重试。",
            file=path,
        )


def write_encoding(path: Path) -> str:
    """原文件带 UTF-8 BOM 时写回也带 BOM，避免产生与翻译无关的 diff。"""
    try:
        with path.open("rb") as f:
            return "utf-8-sig" if f.read(3) == b"\xef\xbb\xbf" else "utf-8"
    except OSError:
        return "utf-8"


def validate_xml(text: str, path: Path):
    """整文件 XML 校验，失败时给出行列号，方便直接定位问题。"""
    try:
        ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        line, col = e.position
        raise MergeError(
            "E_XML_PARSE",
            f"XML 解析失败：{e}（文件 {path.name} 第 {line} 行第 {col} 列）。"
            f"该文件未参与合并，请修复后重试。",
            file=path, line=line,
        )


def _find_tag_end(text: str, open_match: re.Match, tag: str) -> int:
    """从开标签之后扫描，找到同名标签配对的正确闭标签位置（处理嵌套）。"""
    if open_match.group(2) == "/":  # 自闭合 <string name="x"/>
        return open_match.end()
    pattern = _TAG_END_RES[tag]
    depth = 1
    pos = open_match.end()
    while depth > 0:
        m = pattern.search(text, pos)
        if m is None:
            raise ValueError(f"标签 <{tag}> 没有对应的闭标签")
        if m.group(0).startswith("</"):
            depth -= 1
        elif m.group(1) != "/":
            depth += 1
        pos = m.end()
    return pos


def preceding_comments(text: str, start: int) -> str:
    """提取紧贴条目前的注释块，语义对齐 TRAILING_COMMENT_RE，但只向前扫描。"""
    j = start
    while j > 0 and text[j - 1].isspace():
        j -= 1
    first_open = None
    while True:
        k = j
        while k > 0 and text[k - 1] in " \t\r\n":
            k -= 1
        if k >= 3 and text[k - 3:k] == "-->":
            open_at = text.rfind("<!--", 0, k - 3)
            if open_at < 0:
                break
            first_open = open_at
            j = open_at
            continue
        break
    if first_open is None:
        return ""
    lead = first_open
    while lead > 0 and text[lead - 1] in " \t":
        lead -= 1
    return text[lead:start].rstrip()


def extract_key_names(text: str):
    """只收集资源 name，供“key 是否已存在”判断；文件须已通过 XML 校验。"""
    keys = []
    seen = set()
    for m in TAG_OPEN_RE.finditer(mask_non_code(text)):
        name_m = NAME_ATTR_RE.search(m.group(0))
        if not name_m:
            continue
        key = name_m.group(1)
        if key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def extract_entries(text: str, path: Path):
    """
    提取文件中所有资源条目，保留原始 XML 片段（含紧邻的前置注释），
    这样追加到工程文件时不丢失注释、转义和缩进格式。
    返回 {key: entry}，同文件内重复 key 以第一个为准。
    """
    entries = {}
    masked = mask_non_code(text)
    # 条目内可能使用 xliff:g 等前缀，其命名空间声明在 <resources> 根标签上，
    # 单独解析片段时必须带上根标签，否则会误报 unbound prefix
    res_open = resources_open_tag(text, masked)
    for m in TAG_OPEN_RE.finditer(masked):
        tag = m.group(1)
        name_m = NAME_ATTR_RE.search(m.group(0))
        if not name_m:
            continue
        key = name_m.group(1)
        try:
            end = _find_tag_end(masked, m, tag)
        except ValueError as e:
            line = text.count("\n", 0, m.start()) + 1
            raise MergeError("E_XML_PARSE", f"{e}（文件 {path.name} 第 {line} 行）", file=path, line=line)
        raw = text[m.start():end]
        # 紧邻元素之前的注释块（翻译公司常带说明注释，需要一并保留）
        comment = preceding_comments(text, m.start())
        try:
            elem = ET.fromstring((res_open + raw + "</resources>").encode("utf-8"))[0]
        except ET.ParseError as e:
            line = text.count("\n", 0, m.start()) + 1
            raise MergeError(
                "E_XML_PARSE",
                f"资源条目 <{tag} name=\"{key}\"> 解析失败：{e}（文件 {path.name} 第 {line} 行）",
                file=path, line=line,
            )
        if key in entries:
            continue
        entries[key] = {
            "key": key,
            "tag": tag,
            "raw": raw,
            "comment": comment,
            "start": m.start(),
            "end": end,
            "empty": is_empty_value(elem, tag),
            "translatable_false": elem.get("translatable") == "false",
            "signature": value_signature(elem),
        }
    return entries


def is_empty_value(elem, tag) -> bool:
    # itertext 汇总全部后代文本：以 xliff:g 等子元素开头的译文不算空
    if tag == "string":
        return not "".join(elem.itertext()).strip()
    items = elem.findall("item")
    if not items:
        return True
    return all(not "".join(it.itertext()).strip() for it in items)


def value_signature(elem) -> str:
    """用于判断译文是否与工程现有值不同（忽略缩进差异）。"""
    parts = [elem.tag, json.dumps(sorted(elem.attrib.items()), ensure_ascii=False),
             (elem.text or "").strip()]
    for child in elem:
        parts.append(child.tag)
        parts.append(json.dumps(sorted(child.attrib.items()), ensure_ascii=False))
        parts.append("".join(child.itertext()).strip())
    return "|".join(parts)


def indent_snippet(entry: dict, indent: str = "    ") -> str:
    """把原始片段（含注释）规整缩进：去掉公共前导空白后统一加一级缩进。"""
    block = (entry["comment"] + "\n" if entry["comment"] else "") + entry["raw"]
    lines = block.replace("\r\n", "\n").split("\n")
    non_empty = [l for l in lines if l.strip()]
    common = min((len(l) - len(l.lstrip()) for l in non_empty), default=0)
    return "\n".join(indent + l[common:] if l.strip() else "" for l in lines)


def detect_newline(text: str) -> str:
    return "\r\n" if text.count("\r\n") > text.count("\n") / 2 else "\n"


def canonical_dest_name(src_name: str) -> str:
    return "strings.xml" if src_name == "nothing_string.xml" else src_name


class Merger:
    def __init__(self, project_res: Path, translate_res: Path, update_existing=False, dry_run=False):
        self.project_res = project_res
        self.translate_res = translate_res
        self.update_existing = update_existing
        self.dry_run = dry_run
        self.errors = []
        self.issues = {"empty_values": [], "missing_translations": []}
        self.keys_skipped_not_in_project = set()
        self.stats = {"keys_checked": 0, "languages": 0, "added": 0,
                      "updated": 0, "skipped_existing": 0}
        self.created_folders = []
        self.created_files = []
        self.modified_files = []
        self.added_detail = []   # {language, key, file}
        self.updated_detail = []

    # ---------- 校验阶段：所有文件先解析，任何解析失败都在写入前中止 ----------
    def precheck(self):
        if not self.project_res.exists():
            raise MergeError("E_PROJECT_RES_NOT_FOUND",
                             f"工程 res 目录不存在：{self.project_res}。请确认路径拼写和模块是否正确。")
        if not self.project_res.is_dir():
            raise MergeError("E_PROJECT_RES_NOT_DIR",
                             f"工程 res 路径不是目录：{self.project_res}")
        if not self.translate_res.exists():
            raise MergeError("E_TRANSLATE_RES_NOT_FOUND",
                             f"翻译包 res 目录不存在：{self.translate_res}。请确认翻译包已解压且路径正确。")
        if not self.translate_res.is_dir():
            raise MergeError("E_TRANSLATE_RES_NOT_DIR",
                             f"翻译包 res 路径不是目录：{self.translate_res}")

        proj_values = self.project_res / "values"
        if not proj_values.is_dir():
            raise MergeError("E_NO_DEFAULT_VALUES",
                             f"工程 res 下没有 values/ 默认语言目录：{proj_values}。"
                             f"合并以默认语言 key 为基准，缺少它无法继续。")
        proj_files = list_strings_files(proj_values)
        if not proj_files:
            raise MergeError("E_NO_STRING_FILES",
                             f"工程 {proj_values} 下没有可识别的字符串文件"
                             f"（文件名需含 strings/nothing_string/plurals/arrays，且不含 donottranslate）。")

        trans_folders = [f for f in list_values_folders(self.translate_res) if f != "values"]
        if not trans_folders:
            raise MergeError("E_NO_LANGUAGE_FOLDERS",
                             f"翻译包 {self.translate_res} 下没有任何 values-xx 语言文件夹。"
                             f"请确认选择的是包含各语言 values 文件夹的 res 目录（而不是它的上级或某个语言目录本身）。")

        # 全部文件先读入并校验，保证“要么全部可解析后开始写，要么一条不写”
        self.proj_default = {}   # key -> entry
        self.proj_texts = {}     # path -> text
        for f in proj_files:
            text = read_text(f)
            validate_xml(text, f)
            self.proj_texts[f] = text
            for k, e in extract_entries(text, f).items():
                if not e["translatable_false"] and k not in self.proj_default:
                    self.proj_default[k] = e
        if not self.proj_default:
            raise MergeError("E_NO_TRANSLATABLE_KEYS",
                             f"工程默认 values/ 中没有可翻译的 key（全部为 translatable=\"false\" 或文件为空）。")

        package_keys = set()
        for f in list_strings_files(self.translate_res / "values"):
            text = read_text(f)
            validate_xml(text, f)
            package_keys.update(extract_entries(text, f).keys())

        self.lang_data = {}      # lang -> {key: (entry, src_file_name, resources_open_tag)}
        self.lang_texts = {}     # path -> text  工程侧语言文件缓存
        self.lang_existing = {}  # lang -> {key: (path, entry_or_none)}
        for lang in trans_folders:
            entries = {}
            for f in list_strings_files(self.translate_res / lang):
                text = read_text(f)
                validate_xml(text, f)
                res_open = resources_open_tag(text, mask_non_code(text))
                for k, e in extract_entries(text, f).items():
                    if k not in entries:
                        entries[k] = (e, f.name, res_open)
            self.lang_data[lang] = entries

        # 翻译包中存在、但工程默认 values/ 未定义的 key：跳过不导入并在报告中提示
        for lang_entries in self.lang_data.values():
            for k in lang_entries:
                if k not in self.proj_default:
                    self.keys_skipped_not_in_project.add(k)
                else:
                    package_keys.add(k)

        # 增量翻译包只含本次送翻的 key，按工程默认 values/ 的顺序只检查这些 key
        self.merge_keys = [k for k in self.proj_default if k in package_keys]

        # 工程侧已有的语言文件预解析一次，合并阶段不再重复 extract
        for lang in trans_folders:
            key_map = {}
            for f in list_strings_files(self.project_res / lang):
                text = read_text(f)
                validate_xml(text, f)
                self.lang_texts[f] = text
                if self.update_existing:
                    for k, e in extract_entries(text, f).items():
                        key_map.setdefault(k, (f, e))
                else:
                    for k in extract_key_names(text):
                        key_map.setdefault(k, (f, None))
            self.lang_existing[lang] = key_map

    # ---------- 合并阶段 ----------
    def project_lang_keys(self, lang):
        cached = self.lang_existing.get(lang)
        if cached is not None:
            return dict(cached)
        keys = {}
        for f in list_strings_files(self.project_res / lang):
            text = self.lang_texts.get(f, read_text(f))
            if self.update_existing:
                for k, e in extract_entries(text, f).items():
                    keys.setdefault(k, (f, e))
            else:
                for k in extract_key_names(text):
                    keys.setdefault(k, (f, None))
        return keys

    def pick_dest_file(self, lang, src_name):
        """选择工程侧目标文件：同名优先；可规整文件允许落到 strings.xml；否则新建。
        文件名比较忽略大小写，兼容 Windows 大小写不敏感文件系统上的 Strings.xml 等写法。"""
        folder = self.project_res / lang
        existing = list_strings_files(folder)
        for f in existing:
            if f.name.lower() == src_name.lower():
                return f, False
        if src_name in REGULARIZABLE_FILES or src_name == "strings.xml":
            for f in existing:
                if f.name.lower() == "strings.xml":
                    return f, False
        return folder / canonical_dest_name(src_name), True

    def run(self):
        self.precheck()
        pending_new = {}       # path -> (resources_open_tag, [snippets])
        pending_append = {}    # path -> [snippets]
        pending_update = {}    # path -> [(start, end, new_raw)]

        for lang, lang_entries in self.lang_data.items():
            self.stats["languages"] += 1
            existing_keys = self.project_lang_keys(lang)
            for key in self.merge_keys:
                self.stats["keys_checked"] += 1
                found = lang_entries.get(key)
                if found is None:
                    if key in existing_keys:
                        # 翻译包该语言缺这个 key，但工程已有译文，不算缺翻译
                        self.stats["skipped_existing"] += 1
                    else:
                        self.issues["missing_translations"].append(
                            {"language": lang, "key": key,
                             "reason": f"key 在翻译包中存在，但 {lang} 下没有翻译，工程该语言也没有译文"})
                    continue
                entry, src_name, res_open = found
                if entry["empty"]:
                    self.issues["empty_values"].append(
                        {"language": lang, "key": key, "file": src_name,
                         "reason": f"{lang} 语言下 key「{key}」的译文为空，已跳过不导入"})
                    continue
                if key in existing_keys:
                    dest_file, dest_entry = existing_keys[key]
                    if self.update_existing and entry["signature"] != dest_entry["signature"]:
                        text = self.lang_texts[dest_file]
                        new_raw = indent_snippet(entry)
                        pending_update.setdefault(dest_file, []).append(
                            (dest_entry["start"], dest_entry["end"], new_raw))
                        self.stats["updated"] += 1
                        self.updated_detail.append(
                            {"language": lang, "key": key, "file": str(dest_file)})
                    else:
                        self.stats["skipped_existing"] += 1
                    continue
                # 工程中该语言还没有此 key → 追加
                dest_file, is_new = self.pick_dest_file(lang, src_name)
                if is_new and dest_file.exists():
                    # 大小写不敏感文件系统等场景：目标文件实际已存在，按追加处理
                    is_new = False
                snippet = indent_snippet(entry)
                if is_new:
                    if dest_file in pending_new:
                        pending_new[dest_file][1].append(snippet)
                    else:
                        pending_new[dest_file] = (res_open, [snippet])
                else:
                    pending_append.setdefault(dest_file, []).append(snippet)
                existing_keys[key] = (dest_file, entry)  # 防止同 key 重复追加
                self.stats["added"] += 1
                self.added_detail.append(
                    {"language": lang, "key": key, "file": str(dest_file), "new_file": is_new})

        if not self.dry_run:
            self.write_pending(pending_new, pending_append, pending_update)
        return self.build_report()

    def write_pending(self, pending_new, pending_append, pending_update):
        try:
            for path, (res_open, snippets) in pending_new.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                content = ('<?xml version="1.0" encoding="utf-8"?>\n'
                           + res_open + "\n" + "\n".join(snippets) + "\n</resources>\n")
                path.write_text(content, encoding="utf-8", newline="")
                self.created_files.append(str(path))
            for path, snippets in pending_append.items():
                text = self.lang_texts.get(path, read_text(path))
                nl = detect_newline(text)
                idx = mask_non_code(text).rfind("</resources>")
                if idx < 0:
                    raise MergeError("E_DEST_MALFORMED",
                                     f"工程文件缺少 </resources> 结束标签，无法追加：{path}", file=path)
                # 片段内部换行也对齐目标文件，避免 CRLF 文件混入裸 LF
                block = nl.join(s.replace("\n", nl) for s in snippets) + nl
                new_text = text[:idx] + block + text[idx:]
                path.write_text(new_text, encoding=write_encoding(path), newline="")
                self.modified_files.append(str(path))
            for path, updates in pending_update.items():
                # 必须读磁盘上的最新内容：同一文件可能刚被追加过；
                # 追加只发生在 </resources> 之前，不会影响这里基于原文的偏移量
                text = read_text(path)
                nl = detect_newline(text)
                enc = write_encoding(path)
                for start, end, new_raw in sorted(updates, key=lambda u: u[0], reverse=True):
                    text = text[:start] + new_raw.replace("\n", nl) + text[end:]
                path.write_text(text, encoding=enc, newline="")
                if str(path) not in self.modified_files:
                    self.modified_files.append(str(path))
        except MergeError:
            raise
        except OSError as e:
            raise MergeError("E_WRITE_FAILED",
                             f"写入文件失败：{e}。请检查文件是否只读、被占用或无磁盘权限。"
                             f"已写入的文件见报告 modified_files/created_files，可用 git 恢复后重试。")
        # 新建的语言文件夹 = created_files 的父目录中，合并前工程里不存在的
        for cf in self.created_files:
            parent = str(Path(cf).parent)
            if parent not in self.created_folders and self._folder_was_absent(parent):
                self.created_folders.append(parent)

    def _folder_was_absent(self, folder_path):
        # 工程侧语言文件缓存里若有该目录下任何文件，说明目录原本就存在
        prefix = folder_path.replace("\\", "/")
        return not any(str(p).replace("\\", "/").startswith(prefix + "/") for p in self.lang_texts)

    # ---------- 报告 ----------
    def build_report(self):
        has_issues = bool(self.issues["empty_values"] or self.issues["missing_translations"])
        status = "completed_with_issues" if has_issues else "success"
        exit_code = 2 if has_issues else 0
        return {
            "status": status,
            "exit_code": exit_code,
            "dry_run": self.dry_run,
            "project_res": str(self.project_res),
            "translate_res": str(self.translate_res),
            "summary": dict(self.stats),
            "created_folders": self.created_folders,
            "created_files": self.created_files,
            "modified_files": self.modified_files,
            "added": self.added_detail,
            "updated": self.updated_detail,
            "issues": self.issues,
            "keys_skipped_not_in_project": sorted(self.keys_skipped_not_in_project),
            "errors": [e.to_dict() for e in self.errors],
        }


def print_human_summary(report, report_path=None):
    out = io.StringIO()
    out.write("====== TranslateResMerger 合并结果 ======\n")
    status_cn = {"success": "成功，所有翻译资源都处理完了",
                 "completed_with_issues": "合并完成，但存在问题（详见下方）",
                 "failed": "失败"}
    out.write(f"状态: {status_cn.get(report['status'], report['status'])}\n")
    if report.get("dry_run"):
        out.write("模式: dry-run（预览，未写入任何文件）\n")
    s = report.get("summary", {})
    if s:
        out.write(f"检查 key×语言 共 {s.get('keys_checked', 0)} 项，语言 {s.get('languages', 0)} 个；"
                  f"新增 {s.get('added', 0)} 条，更新 {s.get('updated', 0)} 条，"
                  f"已存在跳过 {s.get('skipped_existing', 0)} 条\n")
    for cf in report.get("created_files", []):
        out.write(f"  [新建文件] {cf}\n")
    for mf in report.get("modified_files", []):
        out.write(f"  [修改文件] {mf}\n")
    issues = report.get("issues", {})
    for ev in issues.get("empty_values", []):
        out.write(f"  [空翻译] {ev['language']} / {ev['key']}：{ev['reason']}\n")
    for mt in issues.get("missing_translations", []):
        out.write(f"  [缺翻译] {mt['language']} / {mt['key']}：{mt['reason']}\n")
    skipped_unknown = report.get("keys_skipped_not_in_project") or []
    if skipped_unknown:
        if len(skipped_unknown) <= 30:
            out.write("  [提示] 以下 key 在工程默认 values/ 中未定义，翻译包中的译文已跳过不导入："
                      + ", ".join(skipped_unknown) + "\n")
        else:
            out.write(f"  [提示] 翻译包中存在 {len(skipped_unknown)} 个工程默认 values/ 未定义的 key，"
                      "已跳过不导入，完整列表见报告 keys_skipped_not_in_project\n")
    for err in report.get("errors", []):
        loc = f"（{err['file']}" + (f" 第 {err['line']} 行" if err.get("line") else "") + "）" if err.get("file") else ""
        out.write(f"  [失败原因] {err['code']}: {err['reason']}{loc}\n")
    if report_path:
        out.write(f"详细报告: {report_path}\n")
    sys.stdout.write(out.getvalue())


def failed_report(merger, dry_run, project_res, translate_res, error_dict):
    """失败报告：保留 merger 已积累的统计与明细，errors 只含本次致命错误。"""
    return {
        "status": "failed", "exit_code": 1, "dry_run": dry_run,
        "project_res": str(project_res), "translate_res": str(translate_res),
        "summary": dict(merger.stats),
        "created_folders": list(merger.created_folders),
        "created_files": list(merger.created_files),
        "modified_files": list(merger.modified_files),
        "added": list(merger.added_detail), "updated": list(merger.updated_detail),
        "issues": merger.issues,
        "keys_skipped_not_in_project": sorted(merger.keys_skipped_not_in_project),
        "errors": [error_dict],
    }


def main():
    # Windows 管道默认使用本地代码页（GBK），强制 UTF-8 保证中文报告不乱码
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="合并多语言翻译资源到 Android 工程 res 目录")
    parser.add_argument("--project-res", default="app/src/main/res",
                        help="工程本地 res 目录（默认 app/src/main/res）")
    parser.add_argument("--translate-res", required=True, help="翻译包 res 目录（包含各语言 values-xx 文件夹）")
    parser.add_argument("--dry-run", action="store_true", help="仅预览将发生的变更与问题，不写任何文件")
    parser.add_argument("--update-existing", action="store_true",
                        help="工程中已存在的 key 若译文有变化也覆盖更新（默认只追加缺失的 key）")
    parser.add_argument("--report", help="JSON 报告输出路径（默认 <translate-res>/merge_report.json；dry-run 不写文件）")
    args = parser.parse_args()

    project_res = Path(args.project_res).resolve()
    translate_res = Path(args.translate_res).resolve()
    merger = Merger(project_res, translate_res,
                    update_existing=args.update_existing, dry_run=args.dry_run)
    try:
        report = merger.run()
    except MergeError as e:
        report = failed_report(merger, args.dry_run, project_res, translate_res, e.to_dict())
    except OSError as e:
        report = failed_report(merger, args.dry_run, project_res, translate_res,
                               {"code": "E_IO", "reason": f"文件读写失败：{e}"})
    except Exception as e:
        # 兜底：任何未预期异常也要给出明确 code + 原因，不允许裸 traceback
        report = failed_report(merger, args.dry_run, project_res, translate_res,
                               {"code": "E_UNEXPECTED",
                                "reason": f"未预期的异常：{type(e).__name__}: {e}。"
                                          f"请把该信息反馈给脚本维护者。"})

    report_path = None
    if not args.dry_run:
        report_path = Path(args.report) if args.report else translate_res / "merge_report.json"
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        except OSError as e:
            print_human_summary(report)
            print(f"[失败原因] E_REPORT_WRITE: 报告写入失败：{e}（合并本身状态见上）")
            sys.exit(report["exit_code"] or 1)

    print_human_summary(report, report_path)
    if args.dry_run:
        print("------ dry-run JSON ------")
        print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(report["exit_code"])


if __name__ == "__main__":
    main()