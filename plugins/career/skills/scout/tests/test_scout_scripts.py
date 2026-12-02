from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ats_scan = load("ats_scan")
match_connections = load("match_connections")
build_page = load("build_page")
check_page = load("check_page")


@pytest.fixture()
def brief() -> dict:
    return json.loads((ROOT / "examples" / "brief.example.json").read_text())


def by_id(results: list[dict]) -> dict:
    return {r["id"]: r["pass"] for r in results}


def test_example_brief_builds_and_passes_every_check(brief: dict) -> None:
    page = build_page.build(brief)
    results = check_page.check(page, brief, None)
    assert all(r["pass"] for r in results), [r for r in results if not r["pass"]]


def test_builder_refuses_contact_details(brief: dict) -> None:
    brief["best_fits"][0]["referral"]["path"] = "Write to priya@example.com"
    with pytest.raises(SystemExit):
        build_page.build(brief)
    brief["best_fits"][0]["referral"]["path"] = "Call 303-555-0147"
    with pytest.raises(SystemExit):
        build_page.build(brief)


def test_pay_ranges_and_dates_are_not_read_as_phone_numbers(brief: dict) -> None:
    brief["best_fits"][0]["pay"] = "$148,000-$222,000"
    brief["date_read"] = "2026-03-02"
    assert build_page.contact_details(brief) == []


def test_missing_pay_is_labelled_not_invented(brief: dict) -> None:
    page = build_page.build(brief)
    assert 'data-pay="not-posted"' in page
    assert "Pay not posted" in page


def test_checker_fails_an_aggregator_link(brief: dict) -> None:
    brief["best_fits"][0]["url"] = "https://www.linkedin.com/jobs/view/123"
    assert by_id(check_page.check(build_page.build(brief), brief, None))["C2"] is False


def test_checker_fails_csv_names_when_no_csv_was_supplied(brief: dict) -> None:
    brief["run"]["connections_csv"] = False
    results = by_id(check_page.check(build_page.build(brief), brief, None))
    assert results["P4"] is False
    assert results["C10"] is True


def test_checker_fails_apollo_spend_without_a_yes(brief: dict) -> None:
    spend = copy.deepcopy(brief)
    spend["run"]["apollo"] = {"requested": True, "offered_lookups": 2, "consent": "no answer", "credits_spent": 2}
    assert by_id(check_page.check(build_page.build(spend), spend, None))["A1"] is False
    over = copy.deepcopy(brief)
    over["run"]["apollo"] = {"requested": True, "offered_lookups": 6, "consent": "yes", "credits_spent": 6}
    assert by_id(check_page.check(build_page.build(over), over, None))["A1"] is False
    ok = copy.deepcopy(brief)
    ok["run"]["apollo"] = {"requested": True, "offered_lookups": 3, "consent": "yes", "credits_spent": 3}
    assert by_id(check_page.check(build_page.build(ok), ok, None))["A1"] is True


def test_connections_match_keeps_professional_facts_only(tmp_path: Path) -> None:
    rows = match_connections.load_connections(str(ROOT / "examples" / "Connections.example.csv"))
    assert len(rows) == 4
    assert all(set(r) == {"name", "company", "position", "connected_year"} for r in rows)
    matches = match_connections.match(rows, ["Northwind Robotics", "Harbor Pay", "Lumen Health"])
    assert [p["name"] for p in matches["Northwind Robotics"]] == ["Priya Raman"]
    assert [p["name"] for p in matches["Harbor Pay"]] == ["Marcus Bell"]
    assert matches["Lumen Health"] == []
    assert "example.com" not in json.dumps(matches)
    assert "linkedin.com" not in json.dumps(matches)


def test_keyword_match_does_not_count_the_word_go() -> None:
    assert ats_scan.keyword_hits("You will go above and beyond with Python.", ["Go", "Python"]) == ["Python"]
    assert ats_scan.keyword_hits("Services in Go and Rust.", ["Go", "Rust"]) == ["Go", "Rust"]


def test_pay_is_read_from_posting_text() -> None:
    assert ats_scan.pay_from_text("The range is $127,500 - $195,500 per year.") == "$127,500 - $195,500"
    assert ats_scan.pay_from_text("Competitive pay.") == ""


def test_state_check_ignores_legal_boilerplate() -> None:
    notice = "It is unlawful in Massachusetts to require a lie detector test."
    assert ats_scan.state_check(notice, "Remote, US", "Massachusetts")["hint"] == "not stated"
    listed = "We hire in the following states: Colorado, Massachusetts and Texas."
    assert ats_scan.state_check(listed, "Remote, US", "Massachusetts")["hint"] == "named"
    assert ats_scan.state_check("", "Boston, MA (Hybrid)", "Massachusetts", "MA")["hint"] == "named"
    assert ats_scan.state_check("", "Remote - Madrid", "Massachusetts", "MA")["hint"] == "not stated"
    assert ats_scan.state_check("We operate in 16 states.", "Remote", "Massachusetts", "MA")["hint"] == "restricted"
    vague = "Remote in select states only."
    assert ats_scan.state_check(vague, "Remote, US", "Massachusetts")["hint"] == "restricted"


def test_unreachable_board_is_recorded_as_not_covered(monkeypatch) -> None:
    def refuse(*_args, **_kwargs):
        raise ats_scan.urllib.error.HTTPError("https://example.invalid", 403, "Forbidden", None, None)

    monkeypatch.setattr(ats_scan, "fetch", refuse)
    args = type("A", (), {"titles": [], "roles": [], "exclude": [], "locations": [], "state": "", "keywords": [], "text_chars": 100})()
    result = ats_scan.scan_board("workday:acme.wd5/Careers", args)
    assert result["ok"] is False
    assert "403" in result["reason"]
