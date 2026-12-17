"""scripts/news_stats.py: 점수표로 월 단위 대시보드 JSON 만들기"""
import os
import csv
import sys
import json

import pytest

from conftest import DATA_DIR

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import news_stats  # noqa: E402

COLUMNS = ["결정", "합계", "분야", "출처", "제목", "번역 제목", "링크", "같은 사건", "같은 사안", "지난 사안", "지난 보도"]
CONFIG = {"start": "2026-10-01", "story_min_days": 3, "story_max": 20, "base_months": 3,
          "entities": {"Apple": ["Apple", "애플"], "Meta": ["Meta", "메타"], "OpenAI": ["OpenAI", "GPT"]}}


def write_day(day, rows):
    path = os.path.join(DATA_DIR, "logs", day[:4], day[5:7], f"{day}-점수.csv")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in COLUMNS})


def row(link, decision="목록", field="AI 모델", title="", **links):
    return {"결정": decision, "합계": "70", "분야": field, "출처": "매체", "제목": title or link, "링크": link, **links}


def test_compile_terms_korean_needs_word_end():
    pattern = news_stats.compile_terms(["애플", "메타", "MS"])
    assert pattern.search("애플의 새 칩") and pattern.search("메타가 공개") and pattern.search("MS 발표")
    assert not pattern.search("애플리케이션 보안") and not pattern.search("메타버스") and not pattern.search("MSI 노트북")


def test_build_counts_only_finished_months_and_reported_rows():
    write_day("2026-10-05", [row("a1", "요약", title="Apple chip"), row("a2", "중복", title="Apple chip copy"),
                             row("a3", "제외", title="Apple ad")])
    write_day("2026-11-03", [row("b1", "목록", "보안", title="메타가 공개한 모델")])
    write_day("2026-12-01", [row("c1")])
    index, months, details = news_stats.build(news_stats.read_rows(CONFIG["start"]), CONFIG, until=__import__("datetime").date(2026, 12, 2))
    assert [m["month"] for m in index["months"]] == ["2026-10", "2026-11"]   # 12월은 끝나지 않아 뺌
    october = details["2026-10"]
    assert october["articles"] == 1 and october["summaries"] == 1          # 중복, 제외는 세지 않음
    assert october["companies"] == [{"name": "Apple", "count": 1, "base": None}]   # 앞 달 자료 없음
    november = details["2026-11"]
    assert november["fields"]["report"]["보안"] == 1
    assert {c["name"]: c["base"] for c in november["companies"]} == {"Meta": 0.0, "Apple": 1.0}  # 10월 하루 평균 x 11월 1일
    assert months["months"][1]["companies"] == {"Meta": 1}


def test_build_links_story_across_days():
    write_day("2026-10-01", [row("s1", title="first")])
    write_day("2026-10-02", [row("s2", **{"지난 사안": "s1"})])
    write_day("2026-10-03", [row("s3", **{"같은 사안": "s2"}), row("x1")])
    write_day("2026-11-01", [row("s4", **{"지난 보도": "s3"})])
    _, _, details = news_stats.build(news_stats.read_rows(CONFIG["start"]), CONFIG, until=__import__("datetime").date(2026, 12, 1))
    story = details["2026-10"]["stories"][0]
    assert story["days"] == ["2026-10-01", "2026-10-02", "2026-10-03", "2026-11-01"] and story["articles"] == 4
    assert details["2026-10"]["story_count"] == 1
    assert details["2026-11"]["stories"][0]["start"] == "2026-10-01"      # 달을 넘긴 사안은 두 달 모두에 들어감


def test_main_writes_files(monkeypatch):
    write_day("2026-10-05", [row("a1", title="OpenAI GPT")])
    monkeypatch.setenv("RUN_DATE", "2026-11-02")
    monkeypatch.setattr(news_stats, "load_config", lambda: CONFIG)
    monkeypatch.setattr(news_stats, "DATA_DIR", DATA_DIR)
    news_stats.main()
    out = os.path.join(DATA_DIR, "dashboard")
    with open(os.path.join(out, "index.json"), encoding="utf-8") as f:
        assert json.load(f)["months"] == [{"month": "2026-10", "file": "2026/2026-10.json"}]
    with open(os.path.join(out, "2026", "2026-10.json"), encoding="utf-8") as f:
        assert json.load(f)["companies"][0] == {"name": "OpenAI", "count": 1, "base": None}


def test_main_exits_without_finished_month(monkeypatch):
    write_day("2026-10-05", [row("a1")])
    monkeypatch.setenv("RUN_DATE", "2026-10-20")
    monkeypatch.setattr(news_stats, "load_config", lambda: CONFIG)
    monkeypatch.setattr(news_stats, "DATA_DIR", DATA_DIR)
    with pytest.raises(SystemExit):
        news_stats.main()


def test_real_config_loads():
    config = news_stats.load_config()
    assert config["start"] and config["entities"]
