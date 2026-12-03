"""Local corpus ingestion and auditable, deterministic candidate extraction.

Extraction is deliberately not a model verdict: a case is a passage with its
context, source and temporal role, never an automatically validated trading rule.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from . import storage

EXTRACTOR_VERSION = "2026.11.27.4"
HTML_EXTRACTOR_VERSION = "2026.11.27.3"
IGNORED_DIRS = {".git", ".venv", "node_modules", "__pycache__", "assets", "图片", "我的资源"}
DATE_RE = re.compile(r"(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})日?")
IMAGE_START_RE = re.compile(r"!\[((?:\\.|[^\]\\])*)\]\(")
THEMES = (
    ("计划与执行", "道", ("计划", "预案", "策略", "执行", "知行", "随性", "冲动交易")),
    ("情绪与冲动", "道", ("踏空", "着急", "冲动", "心急", "没忍住", "忍不住", "回本", "膨胀")),
    ("退出与失效", "术", ("止损", "止盈", "卖出", "走人", "割肉", "卖飞", "粘票", "破位", "不及预期")),
    ("市场与周期", "法", ("冰点", "退潮", "周期", "分歧", "量能", "缩量", "流动性", "震荡", "共振")),
    ("预期与催化", "法", ("预期差", "利好", "利空", "催化", "兑现", "发酵", "抢跑", "消息")),
    ("题材与个股地位", "法", ("龙头", "辨识度", "跟风", "题材", "板块", "补涨", "主线", "后排")),
    ("仓位与风险边界", "道", ("仓位", "空仓", "满仓", "风险", "回撤", "开超市", "分仓")),
    ("买点与确认", "术", ("买点", "低吸", "追高", "打板", "竞价", "弱转强", "支撑", "确认", "入场")),
    ("期限与模式一致", "法", ("长线", "短线", "模式", "基本面", "持有", "趋势", "做T", "做t")),
    ("季节与事件窗口", "法", ("月底", "月初", "月头", "年报", "季报", "假期", "节前", "节后", "季节")),
    ("复盘与验证", "道", ("总结", "反思", "复盘", "验证", "回顾", "错误", "教训")),
)
HEADINGS = {
    "闲聊", "闲聊一", "闲聊二", "闲聊三", "行情一览", "市场表现", "市场氛围", "市场热点",
    "指数", "题材", "操作", "今日操作", "个人记录", "个股复盘", "后市观点", "后市操作",
    "方向展望", "个股展望", "明日操作", "明日预期", "明天", "今天", "买入", "卖出",
    "持有", "新开", "赚钱效应", "大盘", "热点", "个股",
}
BOILERPLATE = ("免责声明", "特别提示：文中", "非荐股", "请勿跟票", "扫码关注", "点击在看",
               "版权归原作者", "让生活更有趣", "让理财更容易", "打开支付宝首页", "原作者看到")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def initialize(db_path=None):
    """Initialize only knowledge tables; never call storage.initialize recursively."""
    with storage.connect(db_path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS sr_articles (
          id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, root TEXT NOT NULL,
          source TEXT NOT NULL, author TEXT NOT NULL, title TEXT NOT NULL,
          published_at TEXT, event_date TEXT, body TEXT NOT NULL,
          paragraphs_json TEXT NOT NULL, images_json TEXT NOT NULL,
          metadata_json TEXT NOT NULL, content_hash TEXT NOT NULL,
          extractor_version TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
          imported_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS sr_articles_date ON sr_articles(published_at);
        CREATE INDEX IF NOT EXISTS sr_articles_source ON sr_articles(source,active);
        CREATE INDEX IF NOT EXISTS sr_articles_active_id ON sr_articles(active,id);
        CREATE TABLE IF NOT EXISTS sr_article_revisions (
          article_id TEXT NOT NULL, content_hash TEXT NOT NULL,
          extractor_version TEXT NOT NULL, recorded_at TEXT NOT NULL,
          snapshot_json TEXT NOT NULL,
          PRIMARY KEY(article_id,content_hash,extractor_version));
        CREATE TABLE IF NOT EXISTS sr_cases (
          id TEXT PRIMARY KEY, article_id TEXT NOT NULL REFERENCES sr_articles(id),
          title TEXT NOT NULL, date TEXT, source TEXT NOT NULL, theme TEXT NOT NULL,
          level TEXT NOT NULL, excerpt TEXT NOT NULL, kind TEXT NOT NULL,
          temporal_role TEXT NOT NULL, details_json TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS sr_cases_article ON sr_cases(article_id);
        CREATE INDEX IF NOT EXISTS sr_cases_theme ON sr_cases(theme);
        CREATE TABLE IF NOT EXISTS sr_sources (
          path TEXT PRIMARY KEY, status TEXT NOT NULL, last_import TEXT,
          report_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sr_import_runs (
          id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
          report_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sr_knowledge_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);
        """)
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS sr_article_fts USING fts5(article_id UNINDEXED,title,body,tokenize='trigram')")
            db.execute("INSERT OR REPLACE INTO sr_knowledge_meta VALUES('search_engine','fts5_trigram+like')")
        except sqlite3.OperationalError:
            db.execute("INSERT OR REPLACE INTO sr_knowledge_meta VALUES('search_engine','like')")


def _has_fts(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='sr_article_fts'").fetchone())


def _parse_date(text):
    for match in DATE_RE.finditer(text or ""):
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            continue
    return None


def _source(path):
    value = str(path)
    if "冰川" in value:
        return "爱在冰川", "爱在冰川"
    if "公众号文章" in value:
        return "我的公众号", "用户"
    if "有道云笔记文章" in value:
        return "我的有道", "用户"
    return "自有复盘", "用户"


def _heading(text):
    compact = re.sub(r"[\s#>*：:。\d.、（）()]+", "", text)
    return compact if compact in HEADINGS else None


def _clean_text(text):
    text = html.unescape(text).replace("\xa0", " ").replace("\u200b", "")
    return re.sub(r"[ \t]+", " ", text).strip()


def _extractor_version(path):
    return EXTRACTOR_VERSION if path.suffix.lower() == ".md" else HTML_EXTRACTOR_VERSION


def _markdown_images(text):
    """Yield complete Markdown image spans, including balanced path parentheses.

    Quotes in an optional title and angle-wrapped paths can contain parentheses;
    neither may close the image early. Paths containing spaces remain intact.
    """
    consumed = 0
    for start in IMAGE_START_RE.finditer(text):
        if start.start() < consumed:
            continue
        index, depth, quote, angled = start.end(), 1, None, False
        first_nonspace = index + len(text[index:]) - len(text[index:].lstrip())
        while index < len(text):
            char = text[index]
            if char == "\\" and index + 1 < len(text) and text[index + 1] in "()[]<>\"'\\":
                index += 2
                continue
            if quote:
                if char == quote:
                    quote = None
            elif angled:
                if char == ">":
                    angled = False
            elif char == "<" and index == first_nonspace:
                angled = True
            elif char in "\"'" and (index == first_nonspace or text[index - 1].isspace()):
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    consumed = index + 1
                    yield {"start": start.start(), "end": consumed, "alt": start.group(1),
                           "target": text[start.end():index]}
                    break
            index += 1


def _markdown_image_target(raw):
    """Separate optional title from destination without splitting at whitespace."""
    raw = raw.strip()
    title = None
    if raw.startswith("<"):
        close = re.search(r"(?<!\\)>", raw)
        if close:
            destination, tail = raw[1:close.start()], raw[close.end():].strip()
            if len(tail) >= 2 and ((tail[0] == tail[-1] and tail[0] in "\"'") or (tail[0], tail[-1]) == ("(", ")")):
                title = tail[1:-1]
            return destination, title
    for pattern in (r'^(.*\S)\s+"((?:\\.|[^"\\])*)"\s*$',
                    r"^(.*\S)\s+'((?:\\.|[^'\\])*)'\s*$",
                    r"^(.*\S)\s+\(([^()]*)\)\s*$"):
        match = re.match(pattern, raw)
        if match:
            return match.group(1), match.group(2)
    return raw, title


def _image(path, target, caption=""):
    target = html.unescape(target.strip().strip('"\''))
    parsed = urlparse(target)
    if parsed.scheme in {"http", "https"}:
        return {"path": None, "remote_url": target, "caption": caption,
                "available": False, "reason": "外部图片未下载，不用于自动取证"}
    if parsed.scheme and parsed.scheme != "file":
        return None
    raw = unquote(parsed.path if parsed.scheme == "file" else target.split("?", 1)[0].split("#", 1)[0])
    if not raw:
        return None
    candidate = Path(raw) if Path(raw).is_absolute() else path.parent / raw
    candidate = candidate.resolve()
    return {"path": str(candidate), "caption": caption, "available": candidate.is_file()}


def _parse_document(path, raw):
    """Return clean body plus independently addressable original text locations."""
    source, author = _source(path)
    images, original_metadata = [], {}
    if path.suffix.lower() in {".html", ".htm"}:
        soup = BeautifulSoup(raw, "html.parser")
        title_node = soup.find(id="activity-name") or soup.find("h1") or soup.title
        title = _clean_text(title_node.get_text(" ", strip=True)) if title_node else path.stem
        date_node = soup.find(id="publish_time")
        published = _parse_date(date_node.get_text()) if date_node else None
        author_node = soup.find(id="js_author_name")
        if author_node and author_node.get_text(strip=True):
            author = _clean_text(author_node.get_text(" ", strip=True))
        body_node = soup.find(id="weixin_content") or soup.find(id="js_content") or soup.find("article") or soup.body or soup
        for tag in body_node.find_all(["script", "style", "noscript", "iframe", "form"]):
            tag.decompose()
        for tag in body_node.find_all("img"):
            target = tag.get("src") or tag.get("data-src")
            if target:
                item = _image(path, target, tag.get("alt", ""))
                if item:
                    images.append(item)
        text_items = [_clean_text(x) for x in body_node.get_text("\n", strip=True).splitlines()]
        text_items = [x for x in text_items if x]
        # pN addresses match the source extraction, including skipped disclaimers.
        paragraphs = [{"text": t, "paragraph": n, "locator": f"P{n}", "source_line": None}
                      for n, t in enumerate(text_items, 1) if not any(b in t for b in BOILERPLATE)]
        original_metadata["locator_basis"] = "HTML 正文 #weixin_content/#js_content 非空文本段；P 为段号，非源代码行号"
    else:
        text = raw.decode("utf-8-sig", errors="strict")
        lines = text.splitlines()
        title = next((_clean_text(re.sub(r"^#+\s*", "", l)) for l in lines if l.startswith("# ")), path.stem)
        published = None
        paragraphs = []
        fenced = False
        for n, line in enumerate(lines, 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            if fenced:
                continue
            if re.match(r"\s*(发表日期|发布日期|日期)\s*[:：]", line):
                published = _parse_date(line)
                continue
            if re.match(r"\s*(公众号|作者|原文)\s*[:：]", line):
                key, _, value = re.sub("：", ":", line, count=1).partition(":")
                original_metadata[key.strip()] = value.strip()
                continue
            image_matches = list(_markdown_images(line))
            for match in image_matches:
                destination, image_title = _markdown_image_target(match["target"])
                item = _image(path, destination, match["alt"])
                if item:
                    item["markdown_title"] = image_title
                    images.append(item)
            for match in reversed(image_matches):
                line = line[:match["start"]] + line[match["end"]:]
            line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
            line = re.sub(r"<[^>]+>", "", line)
            line = re.sub(r"^[\s>#]+", "", line)
            # Strip Markdown delimiters, not literal underscores in identifiers
            # or arbitrary punctuation inside an author's evidence text.
            line = re.sub(r"(\*\*|__)(.+?)\1", r"\2", line)
            line = re.sub(r"(?<!\w)([*_])([^\n]+?)\1(?!\w)", r"\2", line)
            line = re.sub(r"`([^`]+)`", r"\1", line)
            line = _clean_text(line)
            if not line or any(b in line for b in BOILERPLATE):
                continue
            paragraphs.append({"text": line, "paragraph": len(paragraphs) + 1,
                               "locator": f"L{n}", "source_line": n})
        original_metadata["locator_basis"] = "Markdown 原文件行号；L 为原文行号"
    published = published or _parse_date(path.name)
    # Only use an explicitly different date in the article title as event_date.
    # A Sunday journal date is never silently treated as a Sunday trade date.
    title_date = _parse_date(title)
    event_date = title_date if title_date and published and title_date < published else None
    for item in paragraphs:
        explicit = re.match(r"(?:实际交易日|交易日期|复盘对象日期)\s*[:：]\s*(.+)", item["text"])
        if explicit:
            event_date = _parse_date(explicit.group(1))
            break
    unique_images = []
    seen = set()
    for item in images:
        key = item.get("path") or item.get("remote_url")
        if key not in seen:
            seen.add(key)
            item["index"] = len(unique_images)
            unique_images.append(item)
    body = "\n\n".join(p["text"] for p in paragraphs)
    content_status = "text" if body.strip() else "image_only" if unique_images else "empty_source"
    content_notes = {
        "text": "已提取可检索文字；图片未自动解读",
        "image_only": "来源为图片帖，没有可提取正文；已保留图片，不生成文字案例",
        "empty_source": "来源文件没有可提取正文或图片；保留来源记录，内容缺失待核查",
    }
    original_metadata.update({
        "format": path.suffix.lower().lstrip("."), "document_date": published,
        "event_date_basis": "标题明确另指日期或正文明确日期" if event_date else "未明确，保留为空",
        "trading_date": None,
        "date_note": "记录日期不等于实际交易日；交易日期未由交割单及交易日历核验",
        "extraction_method": "本地确定性文本提取；未运行语言模型或统计检验",
        "extractor_version": _extractor_version(path),
        "images_reviewed": False,
        "content_status": content_status,
        "content_note": content_notes[content_status],
    })
    return {"title": title, "source": source, "author": author, "published_at": published,
            "event_date": event_date, "body": body, "paragraphs": paragraphs,
            "images": unique_images, "metadata": original_metadata}


def _temporal_role(heading, text):
    if heading in {"后市观点", "后市操作", "方向展望", "个股展望", "明日操作", "明日预期", "明天"}:
        return "prospective", "文中拟议计划，未核验实际形成时间"
    if heading in {"今日操作", "个人记录", "个股复盘", "今天"}:
        return "retrospective", "作者事后自述，不等于可事前执行的规则"
    if heading in {"市场表现", "行情一览", "市场氛围", "市场热点", "指数", "题材", "大盘", "热点"}:
        return "context", "作者对当时市场的观察与解释，未经独立行情核验"
    if re.search(r"(?:明天|明日|下周).{0,45}(?:如果|计划|等待|关注|卖|买|开仓)", text):
        return "prospective", "含面向未来的计划表达，未核验实际形成时间"
    if re.search(r"(?:今天|昨日|昨天|上周).{0,45}(?:买了|卖了|卖出|买入|亏|赚|賺|割了)", text):
        return "retrospective", "作者事后自述，不据此归因收益或验证策略"
    return "unknown", "事前/事后角色不明确，需人工复核"


def _segments(paragraphs):
    """Build multi-paragraph windows; headings and neighbouring reasoning stay attached."""
    segments, current, heading, inherited_role = [], [], "", ""
    for p in paragraphs:
        h = _heading(p["text"])
        if h:
            if current:
                segments.append((inherited_role or heading, current))
                current = []
            heading = h
            if h in {"后市观点", "后市操作", "方向展望", "个股展望", "明日操作", "明日预期", "明天",
                     "今日操作", "个人记录", "个股复盘", "今天", "市场表现", "行情一览", "市场氛围",
                     "市场热点", "指数", "题材", "大盘", "热点"}:
                inherited_role = h
            continue
        current.append(p)
        if sum(len(x["text"]) for x in current) >= 1100 or len(current) >= 10:
            segments.append((inherited_role or heading, current))
            # Context overlap gives explanations near a boundary to both passages.
            current = current[-2:] if len(current) > 2 else []
    if current:
        segments.append((inherited_role or heading, current))
    return [(h, ps) for h, ps in segments if len("".join(p["text"] for p in ps)) >= 35]


def _extract_cases(article):
    if not article["body"].strip():
        # Images and empty exports are sources, not fabricated text examples.
        return []
    candidates = []
    for heading, ps in _segments(article["paragraphs"]):
        text = "\n".join(p["text"] for p in ps)
        scores = []
        for theme, level, cues in THEMES:
            matched = [cue for cue in cues if cue.lower() in text.lower()]
            if matched:
                scores.append((len(matched), theme, level, matched))
        scores.sort(key=lambda item: (-item[0], item[1]))
        # Two distinct cues or a causal/conditional statement is required for a
        # thematic candidate; otherwise preserve the passage as context only.
        substantive = bool(scores and (scores[0][0] >= 2 or re.search("如果|因为|但是|所以|结果|应该|需要|不能|以后", text)))
        primary = scores[0] if substantive else (0, "待归类", "法", [])
        role, limitation = _temporal_role(heading, text)
        kind = "plan" if role == "prospective" else "reflection" if role == "retrospective" else "observation"
        conditional = [p["text"] for p in ps if re.search(r"如果|只要|除非|当.{1,25}时|前提|等待|一旦", p["text"])]
        negative = [p["text"] for p in ps if re.search(r"不能|不再|不及预期|失败|错误|反思|没忍住|冲动|吃.{0,3}面|亏|回撤", p["text"])]
        change = [p["text"] for p in ps if re.search(r"不一样|变化|改变|失效|刻舟求剑|改策略", p["text"])]
        candidates.append({
            "title": f"{article['title']} · {heading or primary[1]}",
            "theme": primary[1], "level": primary[2], "excerpt": text,
            "kind": kind, "temporal_role": role,
            "status": "candidate", "evidence_kind": "原文片段候选",
            "themes": [row[1] for row in scores[:3]],
            "extraction": {"method": "章节与相邻段落窗口＋可解释主题线索", "matched_cues": primary[3],
                           "heading": heading, "classification_confidence": "heuristic_not_validated"},
            "evidence": [{"article_id": article["id"], "quote": p["text"],
                          "locator": p["locator"], "source_line": p.get("source_line"), "role": "context"} for p in ps],
            "conditions_text": conditional, "caution_text": negative, "environment_change_text": change,
            "limitations": [limitation, "主题归类为确定性文本提取，需人工确认；不是自动验证的道法术规则",
                            "自述结果与交易过程分开保存；未核验成交、费用、图片或因果关系"],
        })
    if not candidates:
        ps = article["paragraphs"][:6]
        candidates.append({"title": article["title"] + " · 待人工归类", "theme": "待归类", "level": "法",
                           "excerpt": "\n".join(p["text"] for p in ps), "kind": "observation", "temporal_role": "unknown",
                           "status": "candidate", "evidence_kind": "原文片段候选", "themes": [],
                           "evidence": [{"article_id": article["id"], "quote": p["text"], "locator": p["locator"],
                                         "source_line": p.get("source_line"), "role": "context"} for p in ps],
                           "limitations": ["未提取到明确交易逻辑，仅保留上下文，需人工判读"]})
    return candidates


def _discover(root):
    found, skipped = [], []
    def report_walk_error(error):
        raise error
    for directory, dirs, files in os.walk(root, followlinks=False, onerror=report_walk_error):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not (Path(directory) / d).is_symlink())
        for name in sorted(files):
            path = Path(directory) / name
            if path.suffix.lower() not in {".md", ".html", ".htm"}:
                continue
            if name.lower() in {"agents.md", "readme.md", "index.html", "index.htm"}:
                skipped.append({"path": str(path), "reason": "说明文件或索引页"})
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(root):
                skipped.append({"path": str(path), "reason": "路径不在配置的来源目录内"})
                continue
            if path.suffix.lower() in {".html", ".htm"} and path.with_suffix(".md").exists():
                skipped.append({"path": str(path), "reason": "存在同名 Markdown，跳过 HTML 镜像"})
                continue
            found.append(resolved)
    return found, skipped


def _write_transaction(db, operation, attempts=3):
    """Reserve the write transaction before reading an old version.

    The read/parse/extraction work is outside this boundary. Each article commits
    separately so WAL readers and short application writes can keep progressing.
    """
    for attempt in range(attempts):
        try:
            db.execute("BEGIN IMMEDIATE")
            operation()
            db.commit()
            return attempt
        except sqlite3.OperationalError as exc:
            db.rollback()
            retryable = "locked" in str(exc).lower() or "busy" in str(exc).lower()
            if not retryable or attempt + 1 == attempts:
                raise
            time.sleep(0.05 * (attempt + 1))
        except Exception:
            db.rollback()
            raise


def import_corpus(paths, db_path=None, progress=None):
    """Import every supported article, incrementally, keeping an exact coverage report."""
    initialize(db_path)
    if isinstance(paths, (str, Path)):
        paths = [paths]
    report = {"run_id": "import-" + uuid.uuid4().hex, "status": "running", "started_at": _now(),
              "processed": 0, "total": 0, "imported": 0, "updated": 0, "unchanged": 0,
              "skipped": 0, "missing": 0, "lock_retries": 0,
              "errors": [], "warnings": [], "sources": [], "skipped_files": []}
    queue, seen, valid_roots = [], set(), []
    for value in paths:
        root = Path(value).expanduser().resolve()
        if not root.is_dir():
            report["errors"].append({"path": str(root), "error": "来源目录不存在或不是目录"})
            continue
        if str(root) in valid_roots:
            continue
        valid_roots.append(str(root))
        try:
            files, skipped = _discover(root)
        except OSError as exc:
            report["errors"].append({"path": str(root), "error": str(exc)})
            continue
        report["skipped_files"].extend(skipped)
        report["sources"].append({"path": str(root), "discovered": len(files), "skipped": len(skipped)})
        for path in files:
            key = os.path.normcase(str(path))
            if key not in seen:
                seen.add(key)
                queue.append((path, str(root)))
    report["total"] = len(queue)
    report["skipped"] = len(report["skipped_files"])

    def emit():
        if progress:
            # Full errors/coverage remain in the durable final report. Copy here
            # avoids callback mutation affecting the importer.
            progress(json.loads(_json({k: v for k, v in report.items() if k != "skipped_files"})))

    emit()
    with storage.connect(db_path) as db:
        db.execute("PRAGMA busy_timeout=1500")
        _write_transaction(db, lambda: db.execute("INSERT INTO sr_import_runs VALUES(?,?,NULL,?)", (report["run_id"], report["started_at"], _json(report))))
        fts = _has_fts(db)
        for path, root in queue:
            report["processed"] += 1
            try:
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                file_extractor_version = _extractor_version(path)
                existing = db.execute("SELECT id,content_hash,extractor_version,root,active FROM sr_articles WHERE path=?", (str(path),)).fetchone()
                if existing and existing["content_hash"] == digest and existing["extractor_version"] == file_extractor_version:
                    if not existing["active"] or existing["root"] != root:
                        report["lock_retries"] += _write_transaction(db, lambda: db.execute("UPDATE sr_articles SET active=1,root=? WHERE id=?", (root, existing["id"])))
                    report["unchanged"] += 1
                else:
                    article = _parse_document(path, raw)
                    if article["metadata"]["content_status"] != "text":
                        report["warnings"].append({"path": str(path), "content_status": article["metadata"]["content_status"],
                                                   "detail": article["metadata"]["content_note"]})
                    article_id = existing["id"] if existing else "article-" + hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:24]
                    article["id"] = article_id
                    cases = _extract_cases(article)
                    now = _now()
                    values = (article_id, str(path), root, article["source"], article["author"], article["title"],
                              article["published_at"], article["event_date"], article["body"], _json(article["paragraphs"]),
                              _json(article["images"]), _json(article["metadata"]), digest, file_extractor_version, now, now)
                    def persist():
                        if existing:
                            previous = db.execute("SELECT * FROM sr_articles WHERE id=?", (article_id,)).fetchone()
                            db.execute("INSERT OR IGNORE INTO sr_article_revisions VALUES(?,?,?,?,?)",
                                       (article_id, previous["content_hash"], previous["extractor_version"],
                                        now, _json(dict(previous))))
                        db.execute("""INSERT INTO sr_articles(id,path,root,source,author,title,published_at,event_date,body,
                          paragraphs_json,images_json,metadata_json,content_hash,extractor_version,imported_at,updated_at)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(path) DO UPDATE SET root=excluded.root,source=excluded.source,author=excluded.author,
                          title=excluded.title,published_at=excluded.published_at,event_date=excluded.event_date,body=excluded.body,
                          paragraphs_json=excluded.paragraphs_json,images_json=excluded.images_json,metadata_json=excluded.metadata_json,
                          content_hash=excluded.content_hash,extractor_version=excluded.extractor_version,active=1,updated_at=excluded.updated_at""", values)
                        db.execute("DELETE FROM sr_cases WHERE article_id=?", (article_id,))
                        for n, case in enumerate(cases):
                            case_id = f"{article_id}-case-{n + 1}"
                            db.execute("INSERT INTO sr_cases VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                                       (case_id, article_id, case["title"], article["published_at"], article["source"], case["theme"],
                                        case["level"], case["excerpt"], case["kind"], case["temporal_role"], _json(case)))
                        if fts:
                            db.execute("DELETE FROM sr_article_fts WHERE article_id=?", (article_id,))
                            db.execute("INSERT INTO sr_article_fts(article_id,title,body) VALUES(?,?,?)", (article_id, article["title"], article["body"]))
                    report["lock_retries"] += _write_transaction(db, persist)
                    report["updated" if existing else "imported"] += 1
            except Exception as exc:
                report["errors"].append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
            if report["processed"] % 25 == 0:
                report["lock_retries"] += _write_transaction(db, lambda: db.execute("UPDATE sr_import_runs SET report_json=? WHERE id=?", (_json(report), report["run_id"])))
                emit()
        # Preserve missing articles and citations, but exclude them from current
        # search coverage. Parse failures leave their previous revision intact.
        queue_paths = {str(p) for p, _ in queue}
        missing_ids = []
        for root in valid_roots:
            for row in db.execute("SELECT id,path,active FROM sr_articles WHERE root=?", (root,)).fetchall():
                if row["path"] not in queue_paths and not Path(row["path"]).exists() and row["active"]:
                    missing_ids.append(row["id"])
        report["missing"] = len(missing_ids)
        report["status"] = "completed_with_errors" if report["errors"] else "completed"
        report["finished_at"] = _now()
        def finish_run():
            for article_id in missing_ids:
                db.execute("UPDATE sr_articles SET active=0 WHERE id=?", (article_id,))
            for source in report["sources"]:
                local_errors = [e for e in report["errors"] if e["path"].startswith(source["path"])]
                details = dict(source, errors=local_errors)
                db.execute("INSERT OR REPLACE INTO sr_sources VALUES(?,?,?,?)", (source["path"], "error" if local_errors else "ready", report["finished_at"], _json(details)))
            db.execute("UPDATE sr_import_runs SET finished_at=?,report_json=? WHERE id=?", (report["finished_at"], _json(report), report["run_id"]))
        report["lock_retries"] += _write_transaction(db, finish_run)
    # Only curated candidates get linked. Text extraction cannot activate rules.
    from . import seed_rules
    seed_rules.initialize(db_path)
    seed_rules.refresh_evidence(db_path)
    report["counts"] = stats(db_path)
    emit()
    return report


def _article_summary(row):
    metadata = json.loads(row["metadata_json"])
    return {"id": row["id"], "title": row["title"], "source": row["source"], "author": row["author"],
            "published_at": row["published_at"], "event_date": row["event_date"],
            "excerpt": row["body"][:220], "image_count": len(json.loads(row["images_json"])),
            "path": row["path"], "active": bool(row["active"]),
            "content_status": metadata.get("content_status", "text"),
            "content_note": metadata.get("content_note", "")}


def _tokens(q):
    return [t for t in re.split(r"\s+", str(q).strip()) if t][:12]


def _like(value):
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_articles(q="", source="", year="", page=1, limit=20, db_path=None):
    page, limit = max(1, int(page)), max(1, min(100, int(limit)))
    clauses, params = ["a.active=1"], []
    with storage.connect(db_path) as db:
        for token in _tokens(q):
            if len(token) >= 3 and _has_fts(db):
                clauses.append("a.id IN (SELECT article_id FROM sr_article_fts WHERE sr_article_fts MATCH ?)")
                params.append('"' + token.replace('"', '""') + '"')
            else:
                clauses.append("(a.title LIKE ? ESCAPE '\\' OR a.body LIKE ? ESCAPE '\\')")
                params.extend([_like(token), _like(token)])
        if source:
            clauses.append("a.source=?")
            params.append(source)
        if year:
            clauses.append("substr(a.published_at,1,4)=?")
            params.append(str(year))
        where = " AND ".join(clauses)
        total = db.execute("SELECT count(*) FROM sr_articles a WHERE " + where, params).fetchone()[0]
        rows = db.execute("SELECT a.* FROM sr_articles a WHERE " + where + " ORDER BY a.published_at DESC,a.title LIMIT ? OFFSET ?", params + [limit, (page - 1) * limit]).fetchall()
        facets = {
            "sources": [dict(r) for r in db.execute("SELECT source,count(*) AS count FROM sr_articles WHERE active=1 GROUP BY source ORDER BY source")],
            "years": [dict(r) for r in db.execute("SELECT substr(published_at,1,4) AS year,count(*) AS count FROM sr_articles WHERE active=1 GROUP BY year ORDER BY year DESC")],
        }
    return {"items": [_article_summary(r) for r in rows], "total": total, "page": page, "facets": facets}


def get_article(article_id, db_path=None, content_hash=None):
    with storage.connect(db_path) as db:
        row = db.execute("SELECT * FROM sr_articles WHERE id=?", (article_id,)).fetchone()
        if row is None:
            return None
        historical = bool(content_hash and content_hash != row["content_hash"])
        if historical:
            revision = db.execute("SELECT snapshot_json FROM sr_article_revisions WHERE article_id=? AND content_hash=? ORDER BY recorded_at DESC,extractor_version DESC LIMIT 1", (article_id, content_hash)).fetchone()
            if not revision:
                return None
            row = json.loads(revision["snapshot_json"])
        item = _article_summary(row)
        item.update({"body": row["body"], "paragraphs": json.loads(row["paragraphs_json"]),
                     "metadata": json.loads(row["metadata_json"]), "root": row["root"],
                     "content_hash": row["content_hash"], "updated_at": row["updated_at"],
                     "historical_revision": historical})
        item["images"] = json.loads(row["images_json"])
        for image in item["images"]:
            image["url"] = (f"/api/articles/{article_id}/images/{image['index']}" +
                            (f"?content_hash={row['content_hash']}" if historical else "")) if image.get("path") else None
        item["cases"] = [] if historical else [_case(r) for r in db.execute("SELECT * FROM sr_cases WHERE article_id=? ORDER BY id", (article_id,))]
        return item


def _case(row):
    item = json.loads(row["details_json"])
    item.update({key: row[key] for key in ("id", "article_id", "title", "date", "source", "theme", "level", "excerpt", "kind", "temporal_role")})
    return item


def search_cases(q="", theme="", limit=20, db_path=None, source="", temporal_role="", article_id="", before_date=""):
    limit = max(1, min(100, int(limit)))
    clauses, params = ["a.active=1"], []
    for token in _tokens(q):
        clauses.append("(c.excerpt LIKE ? ESCAPE '\\' OR c.title LIKE ? ESCAPE '\\')")
        params.extend([_like(token), _like(token)])
    for field, value in (("theme", theme), ("source", source), ("temporal_role", temporal_role), ("article_id", article_id)):
        if value:
            clauses.append(f"c.{field}=?")
            params.append(value)
    if before_date:
        try:
            cutoff = date.fromisoformat(str(before_date)).isoformat()
        except (TypeError, ValueError) as exc:
            raise ValueError("案例截止日期必须为有效的 YYYY-MM-DD") from exc
        # Filter BEFORE LIMIT and use publication time, not the date being
        # discussed: a later retrospective was unavailable at the earlier date.
        clauses.append("a.published_at<=?")
        params.append(cutoff)
    with storage.connect(db_path) as db:
        rows = db.execute("SELECT c.* FROM sr_cases c JOIN sr_articles a ON a.id=c.article_id WHERE " + " AND ".join(clauses) + " ORDER BY c.date DESC,c.id LIMIT ?", params + [limit]).fetchall()
    return {"items": [_case(r) for r in rows]}


def summary_stats(db_path=None):
    """Exact active counts without loading article bodies or metadata.

    Both counts share one SQLite statement snapshot, including while an import
    is committing. The active/id and article_id indexes cover both subqueries.
    """
    with storage.connect(db_path) as db:
        row = db.execute("""
            SELECT
              (SELECT count(*) FROM sr_articles WHERE active=1) AS articles,
              (SELECT count(*) FROM sr_articles a
               JOIN sr_cases c ON c.article_id=a.id WHERE a.active=1) AS cases
        """).fetchone()
    return {"articles": row["articles"], "cases": row["cases"],
            "candidate_cases": row["cases"], "summary_only": True}


def stats(db_path=None):
    with storage.connect(db_path) as db:
        articles = db.execute("SELECT count(*) FROM sr_articles WHERE active=1").fetchone()[0]
        cases = db.execute("SELECT count(*) FROM sr_cases c JOIN sr_articles a ON a.id=c.article_id WHERE a.active=1").fetchone()[0]
        source_rows = [dict(r) for r in db.execute("SELECT source,count(*) AS count,min(published_at) AS first_date,max(published_at) AS last_date FROM sr_articles WHERE active=1 GROUP BY source")]
        themes = [dict(r) for r in db.execute("SELECT c.theme,c.level,count(*) AS count FROM sr_cases c JOIN sr_articles a ON a.id=c.article_id WHERE a.active=1 GROUP BY c.theme,c.level ORDER BY count DESC")]
        engine = db.execute("SELECT value FROM sr_knowledge_meta WHERE key='search_engine'").fetchone()
        last = db.execute("SELECT report_json FROM sr_import_runs ORDER BY started_at DESC,rowid DESC LIMIT 1").fetchone()
        report = json.loads(last[0]) if last else None
        if report:
            report.pop("skipped_files", None)
        content_statuses = [dict(r) for r in db.execute("SELECT coalesce(json_extract(metadata_json,'$.content_status'),'text') AS status,count(*) AS count FROM sr_articles WHERE active=1 GROUP BY status")]
        return {"articles": articles, "cases": cases, "candidate_cases": cases, "sources": source_rows,
                "content_statuses": content_statuses,
                "themes": themes, "search_engine": engine[0] if engine else "like", "last_import": report,
                "limitations": ["案例主题来自确定性文本提取，全部待人工确认", "来源观点可以冲突，未自动投票合并为结论",
                                "正文图片保留路径但未自动识别；日期和自述收益未独立核验"]}


def list_sources(db_path=None):
    with storage.connect(db_path) as db:
        return [dict(r, report=json.loads(r["report_json"])) for r in db.execute("SELECT * FROM sr_sources ORDER BY path")]
