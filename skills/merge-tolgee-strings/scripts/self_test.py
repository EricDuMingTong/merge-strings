# -*- coding: utf-8 -*-
"""merge-tolgee-strings 脚本的行为测试：在临时目录构造工程 res 与翻译包，跑真实合并并断言。"""
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

SCRIPT = str(Path(__file__).resolve().parent / "merge_translations.py")
BASE = Path(tempfile.mkdtemp(prefix="trm_test_"))
PASS, FAIL = [], []


def w(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  -> " + detail))


def run(proj, trans, *extra):
    import os
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-I", "-X", "utf8", SCRIPT, "--project-res", str(proj),
                        "--translate-res", str(trans), *extra],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    return r


def make_fixture(root):
    proj, trans = root / "proj_res", root / "trans_res"
    w(proj / "values/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name" translatable="false">CardLab</string>
    <!-- greeting -->
    <string name="hello">Hello</string>
    <string name="world">World</string>
    <string name="only_local">Local only</string>
</resources>
''')
    w(proj / "values/plurals.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <plurals name="city_count">
        <item quantity="one">%d city</item>
        <item quantity="other">%d cities</item>
    </plurals>
</resources>
''')
    w(proj / "values/arrays.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string-array name="arr">
        <item>A</item>
        <item>B</item>
    </string-array>
</resources>
''')
    w(proj / "values-de/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="hello">Hallo-alt</string>
</resources>
''')
    w(trans / "values/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="hello">Hello</string>
    <string name="world">World</string>
    <plurals name="city_count">
        <item quantity="one">%d city</item>
        <item quantity="other">%d cities</item>
    </plurals>
    <string-array name="arr">
        <item>A</item>
        <item>B</item>
    </string-array>
</resources>
''')
    w(trans / "values-de/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <!-- greeting -->
    <string name="hello">Hallo-neu</string>
    <string name="world">Welt</string>
</resources>
''')
    w(trans / "values-de/plurals.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <plurals name="city_count">
        <item quantity="one"></item>
        <item quantity="other"></item>
    </plurals>
</resources>
''')
    w(trans / "values-de/arrays.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string-array name="arr">
        <item>A-de</item>
        <item>B-de</item>
    </string-array>
</resources>
''')
    w(trans / "values-fr/nothing_string.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2">
    <string name="hello">Bonjour</string>
    <string name="world">Monde &amp; ciel</string>
</resources>
''')
    w(trans / "values-ja/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="hello">こんにちは</string>
</resources>
''')
    return proj, trans


root = BASE / "case1"
proj, trans = make_fixture(root)

# --- 1. dry-run：exit 2（有问题），不写任何文件 ---
before = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
r = run(proj, trans, "--dry-run")
after = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
check("dry-run exit=2", r.returncode == 2, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
check("dry-run 不写文件", before == after and not (proj / "values-fr").exists())
check("dry-run 输出 JSON", "------ dry-run JSON ------" in r.stdout)
check("dry-run 无报告文件", not (trans / "merge_report.json").exists())

# --- 2. 正式合并 ---
r = run(proj, trans)
report = json.loads((trans / "merge_report.json").read_text(encoding="utf-8"))
check("merge exit=2", r.returncode == 2, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")
de = (proj / "values-de/strings.xml").read_text(encoding="utf-8")
fr_path = proj / "values-fr/strings.xml"
ja = (proj / "values-ja/strings.xml").read_text(encoding="utf-8")
check("de 追加 world", '<string name="world">Welt</string>' in de)
check("de 保留已有 hello 不覆盖", "Hallo-alt" in de and "Hallo-neu" not in de)
check("de 的 arr 落入 strings.xml", '<string-array name="arr">' in de and "A-de" in de)
check("de 空翻译 plurals 未导入", "city_count" not in de)
check("fr 新建 strings.xml（nothing_string 规整）", fr_path.exists() and not (proj / "values-fr/nothing_string.xml").exists())
fr = fr_path.read_text(encoding="utf-8") if fr_path.exists() else ""
check("fr 保留转义与命名空间", "Monde &amp; ciel" in fr and "xmlns:xliff" in fr)
check("ja 新增 hello", "こんにちは" in ja)
check("empty_values 报告 de/city_count",
      any(i["language"] == "values-de" and i["key"] == "city_count" for i in report["issues"]["empty_values"]))
check("missing_translations 报告 ja/world 与 fr/city_count 等",
      any(i["language"] == "values-ja" and i["key"] == "world" for i in report["issues"]["missing_translations"])
      and any(i["language"] == "values-fr" and i["key"] == "arr" for i in report["issues"]["missing_translations"]))
check("只统计翻译包中的 key，不提示工程其余 key",
      "keys_not_in_package" not in report and "only_local" not in r.stdout
      and report["summary"]["keys_checked"] == 4 * 3,
      f"keys_checked={report['summary']['keys_checked']}")
check("created_folders 含 fr/ja", any("values-fr" in f for f in report["created_folders"])
      and any("values-ja" in f for f in report["created_folders"]))
check("stdout 有明确问题原因", "[空翻译]" in r.stdout and "[缺翻译]" in r.stdout)

# --- 3. 幂等：重跑 added=0 ---
r = run(proj, trans)
rep2 = json.loads((trans / "merge_report.json").read_text(encoding="utf-8"))
check("重跑幂等 added=0", r.returncode == 2 and rep2["summary"]["added"] == 0,
      f"rc={r.returncode} added={rep2['summary']['added']}")

# --- 4. --update-existing 覆盖更新 ---
r = run(proj, trans, "--update-existing")
rep3 = json.loads((trans / "merge_report.json").read_text(encoding="utf-8"))
de = (proj / "values-de/strings.xml").read_text(encoding="utf-8")
check("update-existing 更新 hello", "Hallo-neu" in de and rep3["summary"]["updated"] >= 1,
      f"updated={rep3['summary']['updated']}")
try:
    ET.fromstring(de)
    de_valid = True
except ET.ParseError:
    de_valid = False
check("update 后文件仍是合法 XML", de_valid and de.count("</resources>") == 1)

# --- 5. 翻译包路径不存在 ---
r = run(proj, BASE / "no_such_dir")
check("坏路径 exit=1 + 明确 code", r.returncode == 1 and "E_TRANSLATE_RES_NOT_FOUND" in r.stdout,
      f"rc={r.returncode}\n{r.stdout}")

# --- 6. XML 损坏：全有或全无 ---
root2 = BASE / "case2"
proj2, trans2 = make_fixture(root2)
w(trans2 / "values-ja/strings.xml", '''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="hello">こんにちは</string>
</resources>
'''.replace("</string>", "</strng>"))
before2 = {p: p.read_bytes() for p in proj2.rglob("*") if p.is_file()}
r = run(proj2, trans2)
after2 = {p: p.read_bytes() for p in proj2.rglob("*") if p.is_file()}
check("XML 损坏 exit=1 + E_XML_PARSE + 行号", r.returncode == 1 and "E_XML_PARSE" in r.stdout and "第 3 行" in r.stdout,
      f"rc={r.returncode}\n{r.stdout}")
check("XML 损坏时一条未写（全有或全无）", before2 == after2 and not (proj2 / "values-fr").exists())

# --- 7. 翻译包没有语言文件夹 ---
root3 = BASE / "case3"
proj3, trans3 = make_fixture(root3)
for d in ("values-de", "values-fr", "values-ja"):
    shutil.rmtree(trans3 / d)
r = run(proj3, trans3)
check("无语言文件夹 exit=1 + E_NO_LANGUAGE_FOLDERS",
      r.returncode == 1 and "E_NO_LANGUAGE_FOLDERS" in r.stdout, f"rc={r.returncode}\n{r.stdout}")

# --- 8. 全部干净的合并 exit=0 ---
root4 = BASE / "case4"
proj4, trans4 = root4 / "p", root4 / "t"
w(proj4 / "values/strings.xml", '<resources><string name="a">A</string></resources>')
w(trans4 / "values-de/strings.xml", '<resources><string name="a">A-de</string></resources>')
r = run(proj4, trans4)
check("干净合并 exit=0", r.returncode == 0, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")

# --- 9. 翻译包中存在但工程默认 values/ 未定义的 key：跳过并在报告与输出中提示 ---
root5 = BASE / "case5"
proj5, trans5 = root5 / "p", root5 / "t"
w(proj5 / "values/strings.xml", '<resources><string name="a">A</string></resources>')
w(trans5 / "values-de/strings.xml",
  '<resources><string name="a">A-de</string><string name="extra_only_in_pkg">Extra</string></resources>')
r = run(proj5, trans5)
report5 = json.loads((trans5 / "merge_report.json").read_text(encoding="utf-8"))
de5 = (proj5 / "values-de/strings.xml").read_text(encoding="utf-8")
check("未知 key 跳过且报告 keys_skipped_not_in_project",
      r.returncode == 0 and report5["keys_skipped_not_in_project"] == ["extra_only_in_pkg"]
      and "extra_only_in_pkg" not in de5 and "已跳过不导入" in r.stdout,
      f"rc={r.returncode}\n{r.stdout}")

# --- 10. 翻译包没有默认 values/（如 Tolgee 导出）时，部分语言缺 key 也报缺翻译 ---
root6 = BASE / "case6"
proj6, trans6 = root6 / "p", root6 / "t"
w(proj6 / "values/strings.xml",
  '<resources><string name="a">A</string><string name="b">B</string><string name="c">C</string></resources>')
w(trans6 / "values-de/strings.xml",
  '<resources><string name="a">A-de</string><string name="b">B-de</string>'
  '<string name="extra">Extra</string></resources>')
w(trans6 / "values-fr/strings.xml", '<resources><string name="a">A-fr</string></resources>')
r = run(proj6, trans6)
report6 = json.loads((trans6 / "merge_report.json").read_text(encoding="utf-8"))
missing6 = [(i["language"], i["key"]) for i in report6["issues"]["missing_translations"]]
check("无默认 values/ 的翻译包也能报告缺翻译",
      r.returncode == 2 and missing6 == [("values-fr", "b")]
      and report6["summary"]["keys_checked"] == 2 * 2,
      f"rc={r.returncode} missing={missing6}\n{r.stdout}")

# --- 11. 注释 / CDATA 中的条目不参与合并，也不参与 key 判断 ---
root7 = BASE / "case7"
proj7, trans7 = root7 / "p", root7 / "t"
w(proj7 / "values/strings.xml", '<resources><string name="a">A</string><string name="b">B</string></resources>')
w(proj7 / "values-de/strings.xml", '<resources><!-- <string name="a">alt</string> --></resources>')
w(trans7 / "values-de/strings.xml",
  '<resources><string name="a">A-de<![CDATA[<string name="fake">x</string>]]></string>'
  '<!-- <string name="b">should-not-import</string> --></resources>')
r = run(proj7, trans7)
de7 = (proj7 / "values-de/strings.xml").read_text(encoding="utf-8")
check("翻译包注释条目不导入", "should-not-import" not in de7)
keys7 = {el.get("name") for el in ET.fromstring(de7)}
check("CDATA 内假标签不拆成独立条目", keys7 == {"a"} and "A-de<![CDATA[" in de7, str(keys7))
check("工程注释里的 key 不算已存在", '<string name="a">' in de7 and "A-de" in de7)
check("注释 key 不误报缺翻译", r.returncode == 0, f"rc={r.returncode}\n{r.stdout}")

# --- 12. 以 xliff:g 开头的译文不算空翻译 ---
root8 = BASE / "case8"
proj8, trans8 = root8 / "p", root8 / "t"
w(proj8 / "values/strings.xml",
  '<resources><string name="n_files">%d files</string>'
  '<plurals name="pc"><item quantity="one">%d city</item><item quantity="other">%d cities</item></plurals></resources>')
w(trans8 / "values-de/strings.xml",
  '<resources xmlns:xliff="urn:oasis:names:tc:xliff:document:1.2">'
  '<string name="n_files"><xliff:g example="5" id="count">%d</xliff:g> Dateien</string>'
  '<plurals name="pc"><item quantity="one"><xliff:g id="c">%d</xliff:g> Stadt</item>'
  '<item quantity="other"><xliff:g id="c">%d</xliff:g> Städte</item></plurals></resources>')
r = run(proj8, trans8)
rep8 = json.loads((trans8 / "merge_report.json").read_text(encoding="utf-8"))
de8 = (proj8 / "values-de/strings.xml").read_text(encoding="utf-8")
check("xliff 开头的 string/plurals 正常导入", r.returncode == 0 and "Dateien" in de8 and "Städte" in de8
      and not rep8["issues"]["empty_values"], f"rc={r.returncode}\n{r.stdout}")

# --- 13. 翻译包该语言缺 key、但工程已有译文时不算缺翻译 ---
root9 = BASE / "case9"
proj9, trans9 = root9 / "p", root9 / "t"
w(proj9 / "values/strings.xml", '<resources><string name="a">A</string></resources>')
w(proj9 / "values-fr/strings.xml", '<resources><string name="a">A-fr-old</string></resources>')
w(trans9 / "values-de/strings.xml", '<resources><string name="a">A-de</string></resources>')
w(trans9 / "values-fr/strings.xml", '<resources></resources>')
r = run(proj9, trans9)
rep9 = json.loads((trans9 / "merge_report.json").read_text(encoding="utf-8"))
check("工程已有译文不报缺翻译", r.returncode == 0 and not rep9["issues"]["missing_translations"]
      and rep9["summary"]["skipped_existing"] >= 1, f"rc={r.returncode}\n{r.stdout}")

# --- 14. 非 UTF-8 文件给出 E_ENCODING，而不是裸 traceback ---
root10 = BASE / "case10"
proj10, trans10 = root10 / "p", root10 / "t"
w(proj10 / "values/strings.xml", '<resources><string name="a">A</string></resources>')
bad = trans10 / "values-de/strings.xml"
bad.parent.mkdir(parents=True, exist_ok=True)
bad.write_bytes('<resources><string name="a">A-中文</string></resources>'.encode("gbk"))
r = run(proj10, trans10)
check("非 UTF-8 报 E_ENCODING", r.returncode == 1 and "E_ENCODING" in r.stdout
      and "Traceback" not in r.stderr, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")

# --- 15. 工程语言目录下大小写不同的 Strings.xml 不崩溃（Windows 大小写不敏感） ---
root11 = BASE / "case11"
proj11, trans11 = root11 / "p", root11 / "t"
w(proj11 / "values/strings.xml", '<resources><string name="a">A</string></resources>')
w(proj11 / "values-de/Strings.xml", '<resources><string name="b">B</string></resources>')
w(trans11 / "values-de/strings.xml", '<resources><string name="a">A-de</string></resources>')
r = run(proj11, trans11)
de11 = (proj11 / "values-de/Strings.xml").read_text(encoding="utf-8")
check("大小写不同的既有文件按追加处理", r.returncode == 0 and "A-de" in de11
      and "KeyError" not in r.stderr, f"rc={r.returncode}\n{r.stdout}\n{r.stderr}")

# --- 16. 追加与更新保持 BOM 和 CRLF ---
root12 = BASE / "case12"
proj12, trans12 = root12 / "p", root12 / "t"
w(proj12 / "values/strings.xml",
  '<resources><string name="a">A</string>'
  '<plurals name="pc"><item quantity="one">%d city</item><item quantity="other">%d cities</item></plurals></resources>')
p12 = proj12 / "values-de/strings.xml"
p12.parent.mkdir(parents=True, exist_ok=True)
p12.write_bytes(b'\xef\xbb\xbf<resources>\r\n    <string name="a">A-de-alt</string>\r\n</resources>\r\n')
w(trans12 / "values-de/strings.xml",
  '<resources><string name="a">A-de</string>'
  '<plurals name="pc">\n<item quantity="one">%d Stadt</item>\n<item quantity="other">%d Städte</item>\n</plurals></resources>')
r = run(proj12, trans12)                       # 追加多行 plurals
r2 = run(proj12, trans12, "--update-existing")  # 更新已有 string
data12 = p12.read_bytes()
check("追加/更新保持 BOM", data12.startswith(b'\xef\xbb\xbf'), repr(data12[:20]))
check("追加/更新保持 CRLF", data12.count(b"\n") == data12.count(b"\r\n"),
      f"lf={data12.count(chr(10).encode())} crlf={data12.count(chr(13).encode() + chr(10).encode())}")
try:
    ET.fromstring(data12.decode("utf-8-sig"))
    ok12 = True
except ET.ParseError:
    ok12 = False
check("BOM/CRLF 用例合并后 XML 合法", ok12 and r.returncode == 0 and r2.returncode == 0,
      f"rc={r.returncode},{r2.returncode}\n{r.stdout}\n{r2.stdout}")

# --- 17. tolgee_download 离线测试（URL 解析 / Key 校验 / gitignore / zip 校验） ---
spec = importlib.util.spec_from_file_location("tolgee_download", Path(SCRIPT).parent / "tolgee_download.py")
td = importlib.util.module_from_spec(spec)
spec.loader.exec_module(td)


def dl_code(fn, *a, **kw):
    """执行应失败的下载函数，返回其 DownloadError.code；未抛错返回空串。"""
    try:
        fn(*a, **kw)
        return ""
    except td.DownloadError as e:
        return e.code


base, pid, tags = td.parse_tolgee_url(
    "http://172.30.1.55:8091/projects/166/translations?filters=%7B%22filterTag%22%3A%5B%222026_12_01%22%5D%7D")
check("URL 解析项目号与 Tag", base == "http://172.30.1.55:8091" and pid == "166" and tags == ["2026_12_01"],
      f"{base} {pid} {tags}")
check("URL 无 Tag 返回空列表", td.parse_tolgee_url("http://h:1/projects/9/translations")[2] == [])
check("坏 URL 报 E_TOLGEE_URL_INVALID", dl_code(td.parse_tolgee_url, "not a url") == "E_TOLGEE_URL_INVALID")
check("normalize_tag_value 支持 JSON 串与逗号串",
      td.normalize_tag_value('["a","b"]') == ["a", "b"] and td.normalize_tag_value("a, b") == ["a", "b"])
check("Key 缺失/多行报错码",
      dl_code(td.read_api_key, BASE / "nokey.txt") == "E_TOLGEE_KEY_MISSING"
      and (w(BASE / "twokeys.txt", "a\nb\n") or dl_code(td.read_api_key, BASE / "twokeys.txt") == "E_TOLGEE_KEY_INVALID"))
check("Key 文件缺失时自动创建空文件",
      (BASE / "nokey.txt").is_file() and (BASE / "nokey.txt").read_text(encoding="utf-8") == "")

groot = BASE / "grepo"
(groot / ".git").mkdir(parents=True, exist_ok=True)
keyf = groot / "keys/tolgee_key.txt"
w(keyf, "tgpat_x\n")
(groot / ".gitignore").write_text(".gradle/\n", encoding="utf-8")
added1 = td.ensure_gitignore(groot, keyf)
added2 = td.ensure_gitignore(groot, keyf)
gtext = (groot / ".gitignore").read_text(encoding="utf-8")
check("gitignore 补齐且幂等、无多余空行",
      "keys/tolgee_key.txt" in added1 and "/tolgee_*/" in added1 and added2 == [] and "\n\n" not in gtext,
      repr(gtext))


def zipbytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, c in entries:
            z.writestr(n, c)
    return buf.getvalue()


check("合法 zip 通过校验",
      dl_code(td.validate_zip_contents, zipbytes([("values-de/strings.xml", "<resources/>")])) == "")
check("zip 路径穿越报 E_TOLGEE_ZIP_INVALID",
      dl_code(td.validate_zip_contents,
              zipbytes([("../evil.xml", "x"), ("values-de/a.xml", "<resources/>")])) == "E_TOLGEE_ZIP_INVALID")
check("zip 无 values 报 E_TOLGEE_ZIP_INVALID",
      dl_code(td.validate_zip_contents, zipbytes([("foo.txt", "x")])) == "E_TOLGEE_ZIP_INVALID")

# --- 18. 工程根目录从 cwd 向上查找 ---
groot2 = BASE / "rootfind"
nested = groot2 / "a" / "b"
(groot2 / ".git").mkdir(parents=True, exist_ok=True)
nested.mkdir(parents=True, exist_ok=True)
check("find_project_root 命中 git 根", td.find_project_root(nested) == groot2.resolve())
check("find_project_root 无 git 时退回起点",
      td.find_project_root(BASE / "nogit") == (BASE / "nogit").resolve())

print(f"\n===== {len(PASS)} passed, {len(FAIL)} failed =====")
if FAIL:
    print("FAILED:", FAIL)
print("fixtures:", BASE)
sys.exit(1 if FAIL else 0)