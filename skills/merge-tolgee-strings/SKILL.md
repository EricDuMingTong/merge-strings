---
name: merge-tolgee-strings
description: 把翻译包中的多语言字符串合并进 Android 工程本地 res。支持 /merge-tolgee-strings <翻译包文件夹> 与 /merge-tolgee-strings [tolgee] <Tolgee 回稿网址>（自动下载、解压到工程根目录再合并）。仅在用户显式调用时使用。
disable-model-invocation: true
---

# merge-tolgee-strings

用户显式调用本 SKILL 后，按流程一次执行完并回报结果。目标 **快速完成**：不要查知识库，不要检索业务代码，不要 dry-run，不要编译，不要 git diff，不要对照 HEAD，不要手改 XML，失败后不要重试，不要尝试修复。工程 res 能按下面规则唯一确定时，不要提问模块。

先定位本 SKILL 目录（`SKILL.md` 所在目录，记为 `<SKILL_DIR>`）。安装后常见路径：

- `.agents/skills/merge-tolgee-strings`
- `.claude/skills/merge-tolgee-strings`
- `.cursor/skills/merge-tolgee-strings`

后续脚本一律使用 `<SKILL_DIR>/scripts/...`。路径有空格时加引号；Windows 用 `python`。在工程根目录执行。

## 入口判定

- `/merge-tolgee-strings tolgee <回稿网址>` 或 `/merge-tolgee-strings <回稿网址>`（参数是 http/https 网址即视为回稿网址）：Tolgee 回稿模式，先执行「Tolgee 下载」再执行「通用合并」。
- `/merge-tolgee-strings <翻译包目录>`：本地翻译包模式，直接执行「通用合并」。

## Tolgee 回稿模式

1. **确认 API Key**：检查 `<SKILL_DIR>/scripts/tolgee_key.txt` 是否存在且非空。
   - 不存在：先创建一个空文件（下载脚本检测到缺失时也会自动创建），再按下一条停下引导用户。
   - 不存在或为空：停下，告诉用户前往 `http://172.30.1.55:8091/account/personal-access-tokens` 申请个人 API Key，将单行 Key（`tgpat_xxx`）保存到该文件，询问用户配置完成后告知继续；用户确认后再继续。
   - 不打印 Key 内容；不回退读取环境变量。
   - 同时确保仓库根目录 `.gitignore` 已忽略 Key 文件与下载产物（`**/tolgee_key.txt`、`/tolgee_*/`、`/tolgee_*.zip`）；下载脚本会自动检查并补齐缺失条目，无需手工编辑。
2. **解析网址**：脚本会从 `projects/<项目号>` 解析项目号，从 query 的 `filters={"filterTag":[...]}` 解析 Tag（支持多个）。若网址未携带 Tag，向用户询问 Tag（可多个），通过 `--tag` 传入。
3. **下载并解压**（在仓库根目录执行）：

```bash
python <SKILL_DIR>/scripts/tolgee_download.py --url "<回稿网址>"
```

   网址未带 Tag 时追加 `--tag <tag>`（多个可重复 `--tag`）。
   脚本固定按「Android .xml / 已翻译、已审阅 / 全部语言 / Include tags = 获取到的 Tag」调用 Tolgee 导出接口，将 zip 下载到工程根目录并解压到 `tolgee_<项目号>_<tag>`（多 tag 用 `+` 连接）。目录已存在时先清空再解压。
   失败时按脚本输出的 `[失败原因] E_TOLGEE_*: ...` 如实告知用户并停止，不要重试。
4. 用脚本输出的解压目录作为「通用合并」的翻译包路径，继续执行合并。

## 通用合并

1. 确定工程 res 目录 `--project-res`：
   - 用户明确给出路径时用该路径。
   - 否则若存在 `app/src/main/res`，用它。
   - 否则在工程内查找唯一的 `src/main/res`（忽略 `build/`、`.git/`）；只有一个就用它。
   - 仍无法唯一确定时，停下来请用户指定模块路径。不要猜测。
2. 翻译包路径：Tolgee 模式用脚本输出的解压目录；本地翻译包模式用用户给的目录。若该目录下没有 `values-xx`，只再看一层子目录；仍没有则把路径原样交给脚本，让脚本报错。
3. 在仓库根目录执行一次：

```bash
python <SKILL_DIR>/scripts/merge_translations.py --project-res <工程res路径> --translate-res "<翻译包路径>"
```

   用户明确要求覆盖已有译文时，再加 `--update-existing`。

4. 按脚本退出码和 stdout / `<翻译包>/merge_report.json` 如实汇报：
   - **0**：转述新增 / 更新 / 跳过条数，以及新建的文件夹和文件；若有 `keys_skipped_not_in_project` 提示，说明这些 key 在工程默认 `values/` 未定义，已跳过不导入。
   - **2**：说明合并完成但有问题，按报告列出空翻译、缺翻译的语言 + key（缺翻译仅在工程该语言也没有该 key 译文时报告）；`keys_skipped_not_in_project` 同样提示已跳过。不要机翻补齐。
   - **1**：再读一次 stdout 和 `merge_report.json` 的 `errors[]`，把 `code` + `reason`（含文件、行号）原样告诉用户，然后停止。

失败时可以说“合并失败”，不能说完成或部分成功。
