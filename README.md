# merge-tolgee-strings

把 Android 翻译包（本地 `values-xx` 目录，或 Tolgee 回稿网址）合并进工程本地 `res`。

这是一个 Agent Skill 仓库，供 Claude Code、Cursor、Codex 等工具一键安装。

## 安装

在目标工程根目录执行：

```bash
npx skills add EricDuMingTong/merge-strings --skill merge-tolgee-strings -y
```

只装到当前工程。若要装到本机所有项目：

```bash
npx skills add EricDuMingTong/merge-strings --skill merge-tolgee-strings -g -y
```

指定工具：

```bash
npx skills add EricDuMingTong/merge-strings --skill merge-tolgee-strings -a claude-code -y
npx skills add EricDuMingTong/merge-strings --skill merge-tolgee-strings -a cursor -y
```

安装后在对话里显式调用 `/merge-tolgee-strings`。

## 使用

本地翻译包：

```text
/merge-tolgee-strings <翻译包文件夹>
```

Tolgee 回稿：

```text
/merge-tolgee-strings <Tolgee 回稿网址>
```

Tolgee 模式需要把个人 API Key 写到已安装 Skill 目录下的 `scripts/tolgee_key.txt`（单行 `tgpat_xxx`）。不要把该文件提交进 git。

依赖：Python 3。无需额外 pip 包。

## 仓库结构

```text
skills/merge-tolgee-strings/
  SKILL.md
  scripts/merge_translations.py
  scripts/tolgee_download.py
  scripts/self_test.py
```

本地自检：

```bash
python skills/merge-tolgee-strings/scripts/self_test.py
```
