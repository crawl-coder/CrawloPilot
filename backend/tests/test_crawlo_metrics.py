"""指标解析与成败判定（C6 / C7），夹具是 Crawlo 1.8.0rc1 实际运行的日志"""
from pathlib import Path

import pytest

from app.services.crawlo_metrics import parse_metrics, judge_result, CrawlMetrics
from agent_loader import load_agent

FIXTURES = Path(__file__).parent / "fixtures"
SUCCESS_LOG = (FIXTURES / "crawlo18_success.log").read_text(encoding="utf-8")
ERROR_LOG = (FIXTURES / "crawlo18_start_requests_error.log").read_text(encoding="utf-8")


def test_success_log():
    m = parse_metrics(SUCCESS_LOG)
    assert (m.pages, m.items, m.errors, m.reason) == (4, 3, 0, "finished")
    assert judge_result(0, m) == (True, None)


def test_start_requests_error_log_exit_zero_is_failure():
    m = parse_metrics(ERROR_LOG)
    assert m.reason == "error"
    assert m.items == 0 and m.pages == 0
    assert m.errors == 1  # 只有一行 "- ERROR:"，Traceback 续行不计
    ok, reason = judge_result(0, m)
    assert not ok and "error" in reason


def test_nonzero_exit_is_failure():
    ok, reason = judge_result(2, parse_metrics(SUCCESS_LOG))
    assert not ok and "2" in reason
    assert judge_result(None, CrawlMetrics())[0] is False


def test_warning_not_counted_and_legacy_error_counted():
    text = (
        "2026-01-01 00:00:00,000 - [news] - WARNING: 请求失败\n"
        "2026-01-01 00:00:00,000 - [news] - ERROR: boom\n"
        "[ERROR] legacy\n"
        "[WARNING] legacy warn\n"
        "INFO: no ERROR prefix here\n"
    )
    assert parse_metrics(text).errors == 2


def test_last_stats_dict_wins():
    # 两次统计（如中途统计 + 最终统计）：取最后一处
    combined = SUCCESS_LOG + "\n" + SUCCESS_LOG.replace("'item_successful_count': 3", "'item_successful_count': 7") \
        .replace("'reason': 'finished'", "'reason': 'error'")
    m = parse_metrics(combined)
    assert m.items == 7 and m.reason == "error"


def test_legacy_prefixed_keys_and_crawled_line():
    text = "{'crawlo:item_successful_count': 5, 'crawlo:response_received_count': 9}"
    m = parse_metrics(text)
    assert (m.pages, m.items) == (9, 5)
    m2 = parse_metrics("Crawled 10 pages (at 1 pages/min), scraped 4 items")
    assert (m2.pages, m2.items) == (10, 4)


@pytest.mark.parametrize("text", [SUCCESS_LOG, ERROR_LOG, "", "[ERROR] x\n{'reason': 'shutdown'}"])
def test_agent_parity(text):
    agent = load_agent()
    m = parse_metrics(text)
    am = agent.parse_metrics(text)
    assert (am["pages"], am["items"], am["errors"], am["reason"]) == (m.pages, m.items, m.errors, m.reason)
    for code in (0, 1, None):
        assert agent.judge_result(code, am) == judge_result(code, m)
