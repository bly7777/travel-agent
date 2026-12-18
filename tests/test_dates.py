from datetime import date

from agent.dates import parse_date_range, parse_time_hhmm, resolve_date, weekday_cn


def test_relative_days(base_date):
    assert resolve_date("今天", base_date) == date(2026, 12, 18)
    assert resolve_date("明天", base_date) == date(2026, 12, 19)
    assert resolve_date("后天", base_date) == date(2026, 12, 20)
    assert resolve_date("大后天", base_date) == date(2026, 12, 21)
    assert resolve_date("3天后", base_date) == date(2026, 12, 21)


def test_week_expressions(base_date):
    # 2026-12-18 是周五；下周三 = 12-23
    assert resolve_date("下周三", base_date) == date(2026, 12, 23)
    assert resolve_date("下周一", base_date) == date(2026, 12, 21)
    assert resolve_date("下周日", base_date) == date(2026, 12, 27)
    assert resolve_date("下下周三", base_date) == date(2026, 12, 30)
    assert resolve_date("这周五", base_date) == date(2026, 12, 18)
    assert resolve_date("本周日", base_date) == date(2026, 12, 20)
    # 周五说"周一"→ 即将到来的周一
    assert resolve_date("周一", base_date) == date(2026, 12, 21)
    # 周五说"周日"→ 本周日
    assert resolve_date("周日", base_date) == date(2026, 12, 20)
    assert resolve_date("星期五", base_date) == date(2026, 12, 18)


def test_iso_and_month_day(base_date):
    assert resolve_date("2026-12-23", base_date) == date(2026, 12, 23)
    assert resolve_date("2027/01/05", base_date) == date(2027, 1, 5)
    assert resolve_date("2026年12月23日", base_date) == date(2026, 12, 23)
    assert resolve_date("12月23日", base_date) == date(2026, 12, 23)
    assert resolve_date("12月25号", base_date) == date(2026, 12, 25)


def test_unparseable(base_date):
    assert resolve_date("", base_date) is None
    assert resolve_date("随便哪天", base_date) is None
    assert resolve_date(None, base_date) is None


def test_date_ranges(base_date):
    s, e = parse_date_range("这周五到周日", base_date)
    assert (s, e) == (date(2026, 12, 18), date(2026, 12, 20))
    s, e = parse_date_range("下周三到周五", base_date)
    assert (s, e) == (date(2026, 12, 23), date(2026, 12, 25))
    s, e = parse_date_range("12月23日到25日", base_date)
    assert (s, e) == (date(2026, 12, 23), date(2026, 12, 25))
    s, e = parse_date_range("2026-12-23 至 2026-12-25", base_date)
    assert (s, e) == (date(2026, 12, 23), date(2026, 12, 25))
    s, e = parse_date_range("下周三", base_date)
    assert (s, e) == (date(2026, 12, 23), None)


def test_time_and_weekday(base_date):
    assert parse_time_hhmm("09:30") == 570
    assert parse_time_hhmm("9：05") == 545
    assert parse_time_hhmm("25:00") is None
    assert weekday_cn(base_date) == "周五"


def test_dot_and_compact_dates(base_date):
    assert resolve_date("12.23", base_date) == date(2026, 12, 23)
    assert resolve_date("12.23出发", base_date) == date(2026, 12, 23)
    assert resolve_date("12.23号", base_date) == date(2026, 12, 23)
    assert resolve_date("2026.12.23", base_date) == date(2026, 12, 23)
    # 已过的月日顺延到明年
    assert resolve_date("1.5", base_date) == date(2027, 1, 5)
    assert parse_date_range("12.23-12.25", base_date) == (date(2026, 12, 23), date(2026, 12, 25))
    assert parse_date_range("12.23~12.25", base_date) == (date(2026, 12, 23), date(2026, 12, 25))
    assert parse_date_range("12.23到12.25", base_date) == (date(2026, 12, 23), date(2026, 12, 25))
    assert parse_date_range("12.23-25", base_date) == (date(2026, 12, 23), date(2026, 12, 25))
    assert parse_date_range("2026.12.23-2026.12.25", base_date) == (date(2026, 12, 23), date(2026, 12, 25))
