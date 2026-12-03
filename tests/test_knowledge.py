import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from stockreview import knowledge, seed_rules, storage


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.db = self.base / "knowledge.sqlite3"
        self.own = self.base / "复盘记录"
        self.blog = self.own / "公众号文章"
        self.notes = self.own / "有道云笔记文章" / "股票"
        self.ice = self.base / "爱在冰川" / "html"
        for directory in (self.blog, self.notes, self.ice):
            directory.mkdir(parents=True)
        storage.initialize(self.db)
        knowledge.initialize(self.db)

    def tearDown(self):
        # SQLite connections are owned by the imported app; ensure cleanup on
        # Windows does not depend on delayed garbage collection.
        import gc
        gc.collect()
        self.temp.cleanup()

    def note(self, name, body):
        path = self.notes / name
        path.write_text(body, encoding="utf-8")
        return path

    def test_summary_counts_empty_and_active_articles_only(self):
        self.assertEqual(knowledge.summary_stats(self.db), {
            "articles": 0, "cases": 0, "candidate_cases": 0, "summary_only": True})
        self.note("2026-03-15.md", "## 明天\n如果量能不能确认，那么先等待，不因为题材消息而开仓。\n观察是否有新的承接信息，再记录是否满足原计划。")
        self.note("2026-03-16.md", "## 今日操作\n今天按计划执行退出，随后卖飞；执行与结果分别登记。\n需要把交易过程与结果分开，记录执行情况。")
        knowledge.import_corpus([self.own], self.db)
        full = knowledge.stats(self.db)
        summary = knowledge.summary_stats(self.db)
        self.assertEqual(summary["articles"], 2)
        self.assertGreater(summary["cases"], 0)
        self.assertEqual({key: summary[key] for key in ("articles", "cases", "candidate_cases")},
                         {key: full[key] for key in ("articles", "cases", "candidate_cases")})
        with storage.connect(self.db) as db:
            inactive_id = db.execute("SELECT article_id FROM sr_cases LIMIT 1").fetchone()[0]
            inactive_cases = db.execute("SELECT count(*) FROM sr_cases WHERE article_id=?", (inactive_id,)).fetchone()[0]
            db.execute("UPDATE sr_articles SET active=0 WHERE id=?", (inactive_id,))
        self.assertEqual(knowledge.summary_stats(self.db), {
            "articles": 1, "cases": full["cases"] - inactive_cases,
            "candidate_cases": full["cases"] - inactive_cases, "summary_only": True})
        with storage.connect(self.db) as db:
            # Archived cases remain stored but cannot inflate the active count.
            self.assertEqual(db.execute("SELECT count(*) FROM sr_cases").fetchone()[0], full["cases"])
            db.execute("UPDATE sr_articles SET active=1 WHERE id=?", (inactive_id,))
        self.assertEqual(knowledge.summary_stats(self.db), summary)

    def test_existing_schema_gets_covering_summary_index(self):
        with storage.connect(self.db) as db:
            db.execute("DROP INDEX sr_articles_active_id")
        knowledge.initialize(self.db)
        knowledge.initialize(self.db)
        with storage.connect(self.db) as db:
            columns = [row["name"] for row in db.execute("PRAGMA index_info(sr_articles_active_id)")]
            article_plan = [row["detail"] for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT count(*) FROM sr_articles WHERE active=1")]
            case_plan = [row["detail"] for row in db.execute(
                "EXPLAIN QUERY PLAN SELECT count(*) FROM sr_articles a JOIN sr_cases c ON c.article_id=a.id WHERE a.active=1")]
        self.assertEqual(columns, ["active", "id"])
        self.assertTrue(any("COVERING INDEX sr_articles_active_id" in line for line in article_plan), article_plan)
        self.assertTrue(any("COVERING INDEX sr_articles_active_id" in line for line in case_plan), case_plan)
        self.assertTrue(any("COVERING INDEX sr_cases_article" in line for line in case_plan), case_plan)

    def test_full_import_filters_mirrors_and_unrelated_resources(self):
        doc = self.blog / "2022-08-29_复盘.md"
        doc.write_text("# 心急的复盘\n\n## 今日操作\n今天看到大家上涨，着急追高。\n原计划是等待确认，但是没有执行，所以需要记录下次开仓条件。", encoding="utf-8")
        doc.with_suffix(".html").write_text("<p>同名镜像不应重复</p>", encoding="utf-8")
        (self.blog / "index.html").write_text("<p>索引</p>", encoding="utf-8")
        unrelated = self.own / "有道云笔记文章" / "我的资源"
        unrelated.mkdir()
        (unrelated / "敏感资源.md").write_text("不应导入的非股票资料", encoding="utf-8")
        (self.notes / "raw.note").write_text("原始重复格式", encoding="utf-8")
        self.note("2026-03-15.md", "## 明天\n如果量能不能确认，那么先等待，不因为题材消息而开仓。\n观察是否有新的承接信息，再记录是否满足原计划。")
        (self.ice / "爱在冰川_2019-03-15_测试.html").write_text(
            '<html><h2 id="activity-name">环境变化</h2><span id="js_author_name">爱在冰川</span><em id="publish_time">2019-03-15</em>'
            '<div id="weixin_content"><p>个股展望</p><p>如果明天竞价抢高，原低吸条件就不满足。</p>'
            '<p>因为价格改变，不能直接复用原先的策略，需要重新观察。</p><script>secret_script()</script></div></html>', encoding="utf-8")
        progress = []
        report = knowledge.import_corpus([self.own, self.ice], self.db, progress.append)
        self.assertEqual(report["total"], 3)
        self.assertEqual(report["imported"], 3)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["skipped"], 2)
        self.assertEqual(progress[-1]["status"], "completed")
        self.assertEqual(knowledge.stats(self.db)["articles"], 3)
        self.assertEqual(knowledge.search_articles("不应导入", db_path=self.db)["total"], 0)
        self.assertEqual(knowledge.search_articles("secret_script", db_path=self.db)["total"], 0)
        self.assertEqual(len(knowledge.list_sources(self.db)), 2)
        cases = knowledge.search_cases(q="价格改变", db_path=self.db)["items"]
        self.assertTrue(cases)
        self.assertEqual(cases[0]["temporal_role"], "prospective")
        self.assertEqual(cases[0]["status"], "candidate")
        self.assertGreaterEqual(len(cases[0]["evidence"]), 2)
        self.assertTrue(all(e["locator"].startswith("P") for e in cases[0]["evidence"]))

    def test_incremental_updates_removals_and_corrupt_files_keep_previous(self):
        path = self.note("2026-05-25.md", "## 今日操作\n今天按计划执行退出，随后卖飞；执行与结果分别登记。\n需要把交易过程与结果分开，记录执行情况。")
        first = knowledge.import_corpus([self.own], self.db)
        article_id = knowledge.search_articles(db_path=self.db)["items"][0]["id"]
        original_hash = knowledge.get_article(article_id, self.db)["content_hash"]
        unchanged = knowledge.import_corpus([self.own], self.db)
        self.assertEqual(unchanged["unchanged"], 1)
        path.write_text("## 今日操作\n今天按照计划止损，但需要补充核对逻辑失效的具体证据。\n新的总结是等待承接，不要因为盘中上涨而追高。", encoding="utf-8")
        changed = knowledge.import_corpus([self.own], self.db)
        self.assertEqual(changed["updated"], 1)
        self.assertEqual(knowledge.search_articles(db_path=self.db)["items"][0]["id"], article_id)
        self.assertEqual(knowledge.search_articles("卖飞", db_path=self.db)["total"], 0)
        self.assertEqual(knowledge.search_articles("等待承接", db_path=self.db)["total"], 1)
        archived = knowledge.get_article(article_id, self.db, content_hash=original_hash)
        self.assertIn("卖飞", archived["body"])
        self.assertTrue(archived["historical_revision"])
        self.assertIsNone(knowledge.get_article(article_id, self.db, content_hash="not-a-real-hash"))
        path.write_bytes(b"\xff\xfe\x81")
        failed = knowledge.import_corpus([self.own], self.db)
        self.assertEqual(failed["status"], "completed_with_errors")
        self.assertEqual(len(failed["errors"]), 1)
        self.assertIn("等待承接", knowledge.get_article(article_id, self.db)["body"])
        path.unlink()
        removed = knowledge.import_corpus([self.own], self.db)
        self.assertEqual(removed["missing"], 1)
        self.assertEqual(knowledge.search_articles(db_path=self.db)["total"], 0)
        self.assertFalse(knowledge.get_article(article_id, self.db)["active"])

    def test_dates_original_locations_and_image_paths(self):
        image = self.blog / "assets" / "chart.png"
        image.parent.mkdir()
        image.write_bytes(b"fake image")
        path = self.blog / "2021-07-27_早盘复盘.md"
        path.write_text("# 早盘——2021-7-26复盘\n\n发表日期：2021-07-27\n\n## 今日操作\n今天没有开仓，因为市场承接不明，继续观察。\n![观察图](assets/chart.png)\n", encoding="utf-8")
        self.note("2026-03-15.md", "周日只记录下周计划，不代表周日发生交易。\n如果触发条件没有确认，则继续等待。")
        knowledge.import_corpus([self.own], self.db)
        item = knowledge.get_article(knowledge.search_articles("承接不明", db_path=self.db)["items"][0]["id"], self.db)
        self.assertEqual(item["published_at"], "2021-07-27")
        self.assertEqual(item["event_date"], "2021-07-26")
        self.assertIsNone(item["metadata"]["trading_date"])
        self.assertTrue(any(p["locator"] == "L6" for p in item["paragraphs"]))
        self.assertEqual(item["images"][0]["path"], str(image.resolve()))
        self.assertTrue(item["images"][0]["url"].endswith("/images/0"))
        sunday = knowledge.get_article(knowledge.search_articles("周日", db_path=self.db)["items"][0]["id"], self.db)
        self.assertIsNone(sunday["event_date"])

    def test_markdown_images_separate_titles_and_preserve_spaces(self):
        directory = self.notes / "assets with spaces"
        directory.mkdir()
        names = ["plain.jpg", "angle image.png", "bare image.png", "chart(1).png", "Bob's chart.png"]
        for name in names:
            (directory / name).write_bytes(b"picture")
        path = self.note("2030-01-07.md", "\n".join([
            "# 图片标记合成样本",
            '前面文字![](assets with spaces/plain.jpg "null")后面文字',
            '![观察图](<assets with spaces/angle image.png> "图题 (说明)")',
            "![空格路径](assets with spaces/bare image.png '单引号标题')",
            '![括号路径](assets with spaces/chart(1).png "带 ) 的标题")',
            "![文件名撇号](<assets with spaces/Bob's chart.png>)",
        ]))
        report = knowledge.import_corpus([self.own], self.db)
        self.assertEqual(report["errors"], [])
        item = knowledge.get_article(knowledge.search_articles(db_path=self.db)["items"][0]["id"], self.db)
        self.assertEqual(len(item["images"]), 5)
        self.assertTrue(all(i["available"] for i in item["images"]))
        self.assertEqual([i["path"] for i in item["images"]], [str((directory / n).resolve()) for n in names])
        self.assertEqual(item["images"][0]["markdown_title"], "null")
        self.assertEqual(item["images"][3]["markdown_title"], "带 ) 的标题")
        self.assertIn("前面文字后面文字", item["body"])
        self.assertNotIn("assets with spaces", item["body"])
        self.assertEqual(item["metadata"]["extractor_version"], knowledge.EXTRACTOR_VERSION)

    def test_chinese_search_filters_quotes_and_like_metacharacters(self):
        self.note("2026-06-29.md", "## 今日操作\n等待承接确认后再做计划，今天没有冲动开仓。\n记录字面字符 100% 和变量 A_B，不把它们当SQL通配符。")
        self.note("2025-06-29.md", "## 今日操作\n今天也是等待承接确认，但发生在不同年份。\n没有记录百分号，只有1000元的例子。")
        knowledge.import_corpus([self.own], self.db)
        self.assertEqual(knowledge.search_articles("承接", db_path=self.db)["total"], 2)
        self.assertEqual(knowledge.search_articles("等待承接", year="2026", source="我的有道", db_path=self.db)["total"], 1)
        self.assertEqual(knowledge.search_articles("%", db_path=self.db)["total"], 1)
        self.assertEqual(knowledge.search_articles("A_B", db_path=self.db)["total"], 1)
        self.assertEqual(knowledge.search_articles("_", db_path=self.db)["total"], 1)
        self.assertEqual(knowledge.search_articles("' OR 1=1 --", db_path=self.db)["total"], 0)
        self.assertEqual(knowledge.search_articles('"', db_path=self.db)["total"], 0)

    def test_exact_evidence_linking_and_protection_of_user_edits(self):
        synthetic_quote = "这次退出符合演练方案，后续价格变化另记"
        self.note("2030-01-07.md", "## 今日操作\n样例甲：" + synthetic_quote + "。\n需要把结果与执行分开记录。")
        locator = self.base / "seed-evidence-locators.json"
        locator.write_text(json.dumps({"references": {"follow_plan": {
            "author": "用户", "date": "2030-01-07", "quote": synthetic_quote,
        }}}, ensure_ascii=False), encoding="utf-8")
        knowledge.import_corpus([self.own], self.db)
        rule = storage.get_record("rules", "seed-process_outcome", self.db)
        self.assertEqual(rule["status"], "candidate")
        self.assertEqual(rule["evidence_status"], "partial")
        self.assertEqual(len(rule["evidence"]), 1)
        reference = rule["evidence"][0]
        article = knowledge.get_article(reference["article_id"], self.db)
        self.assertIn(reference["quote"], article["body"])
        self.assertEqual(reference["locator"], "L2")
        self.assertFalse(reference["outcome_verified"])
        before_version = rule["version"]
        seed_rules.refresh_evidence(self.db)
        self.assertEqual(storage.get_record("rules", rule["id"], self.db)["version"], before_version)
        locator.unlink()
        seed_rules.refresh_evidence(self.db)
        self.assertEqual(storage.get_record("rules", rule["id"], self.db)["evidence"], rule["evidence"])
        changed = dict(rule, title="我的人工修改规则", review_note="已人工检查，保留当前证据")
        saved = storage.put_record("rules", rule["id"], changed, self.db, expected_version=rule["version"])
        seed_rules.refresh_evidence(self.db)
        after = storage.get_record("rules", rule["id"], self.db)
        self.assertEqual(after["title"], "我的人工修改规则")
        self.assertEqual(after["version"], saved["version"])

    def test_generic_evidence_remains_context_and_corrupt_private_specs_preserve_cards(self):
        self.note("2030-01-07.md", "## 今日操作\n这是一段合成演练：按计划卖出后，继续记录价格变化，但不把单笔结果当成策略证明。")
        knowledge.import_corpus([self.own], self.db)
        rule = storage.get_record("rules", "seed-process_outcome", self.db)
        self.assertEqual(rule["evidence_status"], "context_candidates")
        self.assertTrue(rule["evidence"])
        self.assertTrue(all(e["role"] == "context" and e["verification"] == "generic_keyword_candidate" for e in rule["evidence"]))
        (self.base / "seed-evidence-locators.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            seed_rules.refresh_evidence(self.db)
        self.assertEqual(storage.get_record("rules", rule["id"], self.db), rule)

    def test_missing_sources_reported_and_source_conflicts_not_merged(self):
        self.note("2026-01-02.md", "## 明天\n如果市场没有确认，就不抄底，继续空仓等待。\n需要更多量能证据，当前消息不够。")
        (self.ice / "爱在冰川_2019-01-02_相反.html").write_text(
            '<div id="weixin_content"><p>个股展望</p><p>如果市场继续下跌，可以低吸抄底。</p><p>作者判断属于首次分歧，期待明天修复。</p></div>', encoding="utf-8")
        report = knowledge.import_corpus([self.own, self.ice, self.base / "missing"], self.db)
        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(report["imported"], 2)
        cases = knowledge.search_cases("抄底", db_path=self.db)["items"]
        self.assertEqual({c["source"] for c in cases}, {"我的有道", "爱在冰川"})
        self.assertTrue(all(c["status"] == "candidate" for c in cases))
        self.assertEqual(len(seed_rules.templates()), 16)
        self.assertEqual(sum(r["level"] == "道" for r in seed_rules.templates()), 6)

    def test_picture_only_and_empty_sources_are_preserved_without_fake_cases(self):
        image = self.ice / "chart.png"
        image.write_bytes(b"image bytes")
        (self.ice / "爱在冰川_2019-04-05_图片.html").write_text(
            '<html><title>图片</title><div id="weixin_content"><img src="chart.png"></div></html>', encoding="utf-8")
        (self.ice / "爱在冰川_2019-02-07_闲聊.html").write_text(
            '<html><title>闲聊</title><div id="weixin_content"></div></html>', encoding="utf-8")
        report = knowledge.import_corpus([self.ice], self.db)
        self.assertEqual(report["imported"], 2)
        self.assertEqual(report["errors"], [])
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual(knowledge.stats(self.db)["cases"], 0)
        items = knowledge.search_articles(db_path=self.db)["items"]
        self.assertEqual({i["content_status"] for i in items}, {"image_only", "empty_source"})
        picture = knowledge.get_article(next(i["id"] for i in items if i["content_status"] == "image_only"), self.db)
        self.assertEqual(picture["body"], "")
        self.assertEqual(picture["cases"], [])
        self.assertEqual(picture["images"][0]["path"], str(image.resolve()))
        self.assertFalse(picture["metadata"]["images_reviewed"])

    def test_case_cutoff_uses_publication_day_before_limit(self):
        self.note("2026-05-01.md", "## 今日操作\n如果没有承接则继续等待。这是早期可用的案例。\n原定计划为低吸，条件没有满足，不因为题材消息而追高。")
        self.note("2026-06-01.md", "## 今日操作\n如果没有承接则继续等待。这是较新的案例。\n原定计划为低吸，条件没有满足，不因为题材消息而追高。")
        future = self.blog / "2026-07-01_回顾.md"
        future.write_text("# 回顾2026-04-01复盘\n发表日期：2026-07-01\n## 今日操作\n如果没有承接则继续等待。这篇回顾讨论四月，但直到七月才发表。\n不能把事后信息带回过去的决策，也不能因题材消息而追高。", encoding="utf-8")
        knowledge.import_corpus([self.own], self.db)
        selected = knowledge.search_cases("承接", limit=1, before_date="2026-05-10", db_path=self.db)["items"]
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["date"], "2026-05-01")
        self.assertEqual(knowledge.search_cases("承接", before_date="2026-04-15", db_path=self.db)["items"], [])
        with self.assertRaises(ValueError):
            knowledge.search_cases(before_date="not-a-date", db_path=self.db)

    def test_incremental_import_allows_parallel_reads_and_application_writes(self):
        paths = [self.note(f"2030-01-07_样本{n:03}.md",
                          "## 今日操作\n如果市场承接不足就等待。这是合成案例，用于测试原计划与执行的分离。\n需要明确观察条件，不能因为题材消息就追高。") for n in range(35)]
        knowledge.import_corpus([self.own], self.db)
        for path in paths:
            path.write_text(path.read_text(encoding="utf-8") + "\n第二次导入补充：记录退出条件，并保留原版本证据。", encoding="utf-8")
        started, stop = threading.Event(), threading.Event()
        application_operations = []

        def browse_and_save():
            started.set()
            count = 0
            while not stop.is_set() or count < 2:
                storage.put_record("reviews", "parallel-review", {"note": "合成盘中观察", "number": count}, self.db)
                result = knowledge.search_articles("承接", limit=3, db_path=self.db)
                self.assertEqual(result["total"], 35)
                application_operations.append(count)
                count += 1
                time.sleep(0.002)

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(browse_and_save)
            self.assertTrue(started.wait(2))
            try:
                report = knowledge.import_corpus([self.own], self.db)
                operations_before_end = len(application_operations)
            finally:
                stop.set()
            future.result(timeout=10)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["updated"], 35)
        self.assertGreaterEqual(operations_before_end, 2)
        self.assertEqual(knowledge.search_articles("第二次导入", db_path=self.db)["total"], 35)


if __name__ == "__main__":
    unittest.main()
