"""뉴스 대시보드용 통계를 월 단위 JSON으로 만든다. 점수표(archive/logs/YYYY/MM/날짜-점수.csv)만 읽고 Gemini는 부르지 않는다.

    uv run --locked scripts/news_stats.py    실행 날짜(RUN_DATE, 없으면 오늘) 전에 끝난 달까지

결과 (archive/dashboard/, 대시보드가 브라우저에서 읽음):
    index.json           있는 달 목록과 파일 경로, 분야 이름
    months.json          달별 분야 건수와 회사 언급 수 (추이 그래프용)
    YYYY/YYYY-MM.json    그달 상세: 기사 수, 분야 비중, 회사 언급과 비교 기준, 여러 날 이어진 사안

대상 기사는 리포트에 실린 기사(결정이 요약 또는 목록)다. 설정은 config/news_stats.yml.
월간 워크플로(.github/workflows/monthly-stats.yml)가 매달 실행한다. 날마다 돌릴 필요는 없다.
"""
import os
import re
import csv
import sys
import glob
import json
import calendar
import datetime
import collections

import yaml

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("PIPELINE_DATA_DIR") or os.path.join(ROOT_DIR, "archive")
CONFIG_PATH = os.path.join(ROOT_DIR, "config", "news_stats.yml")
FIELDS = ["AI 모델", "AI 에이전트", "보안", "신기술", "기타"]   # evaluate.py의 대표 분야와 같은 순서
LINK_COLUMNS = ("같은 사건", "같은 사안", "지난 사안", "지난 보도")   # evaluate.STORY_LINK_COLUMNS와 같음
REPORTED = ("요약", "목록")
# 한글 이름 뒤에 붙어도 같은 이름으로 볼 조사. 이 밖의 한글이 붙으면 다른 말로 본다 ("애플리케이션", "메타버스")
PARTICLES = "의|가|이|은|는|와|과|에|을|를|도|로|으로|에서|에게|와의|과의|처럼|까지|보다|만"


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    for key in ("start", "story_min_days", "story_max", "base_months", "entities"):
        if key not in config:
            raise ValueError(f"{path}: {key}가 없습니다.")
    if not isinstance(config["entities"], dict) or not all(isinstance(v, list) and v for v in config["entities"].values()):
        raise ValueError(f"{path}: entities는 {{이름: [찾을 말, ...]}} 형식이어야 합니다.")
    return config


def compile_terms(terms):
    """영문은 앞뒤가 영문자가 아닐 때, 한글은 앞에 한글이 없고 뒤에 한글이 없거나 조사만 올 때 찾는다."""
    parts = []
    for term in terms:
        if re.search(r"[가-힣]", term):
            parts.append(rf"(?<![가-힣]){re.escape(term)}(?=(?:{PARTICLES})?(?![가-힣]))")
        else:
            parts.append(rf"(?<![A-Za-z]){re.escape(term)}(?![A-Za-z])")
    return re.compile("|".join(parts))


def run_date():
    raw = os.environ.get("RUN_DATE", "").strip()
    return datetime.date.fromisoformat(raw) if raw else datetime.date.today()


def month_range(month):
    year, mon = map(int, month.split("-"))
    return f"{month}-01", f"{month}-{calendar.monthrange(year, mon)[1]:02d}"


def read_rows(start):
    rows = []
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "logs", "*", "*", "*-점수.csv"))):
        day = os.path.basename(path)[:10]
        if day < start:
            continue
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                row["_day"] = day
                rows.append(row)
    return rows


def score(row):
    try:
        return float(row.get("합계") or 0)
    except ValueError:
        return 0.0


def title(row):
    return row.get("번역 제목") or row.get("제목") or ""


def build_stories(rows, reported, min_days):
    """링크 열로 이은 기사 무리 중 min_days일 이상 리포트에 실린 사안. 제목은 무리에서 점수가 가장 높은 기사."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for row in rows:
        if row.get("링크"):
            find(row["링크"])
            for column in LINK_COLUMNS:
                if row.get(column):
                    parent[find(row["링크"])] = find(row[column])
    groups = collections.defaultdict(list)
    for row in reported:
        groups[find(row["링크"])].append(row)
    stories = []
    for items in groups.values():
        days = sorted({row["_day"] for row in items})
        if len(days) < min_days:
            continue
        items.sort(key=lambda row: (row["_day"], -score(row)))
        best = max(items, key=score)
        stories.append({
            "title": title(best), "link": best["링크"],
            "field": collections.Counter(row.get("분야") or "기타" for row in items).most_common(1)[0][0],
            "start": days[0], "end": days[-1], "days": days, "articles": len(items),
            "items": [{"day": row["_day"], "title": title(row), "source": row.get("출처", ""), "link": row["링크"]} for row in items],
        })
    return stories


def build(rows, config, until):
    """until 전에 끝난 달마다 상세 dict를 만든다. 반환: (index, months, {달: 상세})"""
    patterns = {name: compile_terms(terms) for name, terms in config["entities"].items()}
    reported = [row for row in rows if row.get("결정") in REPORTED and row.get("링크")]
    log_days = sorted({row["_day"] for row in rows})
    months = sorted(m for m in {day[:7] for day in log_days} if month_range(m)[1] < str(until))
    stories = build_stories(rows, reported, config["story_min_days"])
    mentions = collections.defaultdict(collections.Counter)
    for row in reported:
        text = f"{row.get('제목', '')} {row.get('번역 제목', '')}"
        mentions[row["_day"]].update(name for name, pattern in patterns.items() if pattern.search(text))

    details, month_rows = {}, []
    for month in months:
        first, last = month_range(month)
        days = [day for day in log_days if day[:7] == month]
        items = [row for row in reported if row["_day"][:7] == month]
        # 분야 비중은 분야 열이 있는 기사만 센다 (점수표에 분야 열이 생기기 전 기사는 뺌)
        report = collections.Counter(row["분야"] for row in items if row.get("분야"))
        summary = collections.Counter(row["분야"] for row in items if row.get("분야") and row["결정"] == "요약")
        count = collections.Counter()
        for day in days:
            count.update(mentions[day])
        # 비교 기준: 앞 base_months개월(달력 기준)에 로그가 있는 날의 하루 평균 x 그달 로그가 있는 날 수
        base_start = datetime.date.fromisoformat(first)
        for _ in range(config["base_months"]):
            base_start = (base_start - datetime.timedelta(days=1)).replace(day=1)
        base_days = [day for day in log_days if str(base_start) <= day < first]
        base_total = collections.Counter()
        for day in base_days:
            base_total.update(mentions[day])
        companies = []
        for name in config["entities"]:
            base = round(base_total[name] / len(base_days) * len(days), 1) if base_days else None
            if count[name] or (base or 0) >= 1:
                companies.append({"name": name, "count": count[name], "base": base})
        companies.sort(key=lambda c: (-c["count"], -(c["base"] or 0)))
        in_month = [s for s in stories if any(day[:7] == month for day in s["days"])]
        in_month.sort(key=lambda s: (-sum(day[:7] == month for day in s["days"]), -len(s["days"]), -s["articles"]))
        details[month] = {
            "month": month, "range": [first, last], "covered": [days[0], days[-1]], "days": len(days),
            "articles": len(items), "summaries": sum(row["결정"] == "요약" for row in items),
            "has_field": bool(report), "field_from": min((row["_day"] for row in items if row.get("분야")), default=None),
            "fields": {"report": {f: report[f] for f in FIELDS}, "summary": {f: summary[f] for f in FIELDS}},
            "companies": companies, "base_months": config["base_months"], "base_days": len(base_days),
            "stories": in_month[:config["story_max"]], "story_count": len(in_month),
        }
        month_rows.append({"month": month, "days": len(days), "articles": len(items), "has_field": bool(report),
                           "field_from": details[month]["field_from"], "report": details[month]["fields"]["report"],
                           "summary": details[month]["fields"]["summary"], "companies": dict(count)})
    index = {"updated": str(until), "fields": FIELDS,
             "months": [{"month": m, "file": f"{m[:4]}/{m}.json"} for m in months]}
    return index, {"months": month_rows}, details


def write(out_dir, index, months, details):
    os.makedirs(out_dir, exist_ok=True)
    for month, detail in details.items():
        os.makedirs(os.path.join(out_dir, month[:4]), exist_ok=True)
        with open(os.path.join(out_dir, month[:4], f"{month}.json"), "w", encoding="utf-8") as f:
            json.dump(detail, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out_dir, "months.json"), "w", encoding="utf-8") as f:
        json.dump(months, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)


def main():
    config = load_config()
    until = run_date()
    rows = read_rows(config["start"])
    if not rows:
        sys.exit(f"점수표가 없습니다: {os.path.join(DATA_DIR, 'logs')} ({config['start']} 이후)")
    index, months, details = build(rows, config, until)
    if not details:
        sys.exit(f"{until} 전에 끝난 달이 없습니다 (시작 {config['start']}).")
    out_dir = os.path.join(DATA_DIR, "dashboard")
    write(out_dir, index, months, details)
    print(f"{len(details)}개월 ({', '.join(details)}) -> {out_dir}")


if __name__ == "__main__":
    main()
