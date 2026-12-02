from __future__ import annotations

import importlib.util
import json
import textwrap
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


boards = load("mission_boards")
preferences = load("preferences")
score_roles = load("score_roles")

PAGE = (FIXTURES / "getro_board_page.html").read_text()
API = (FIXTURES / "getro_api_search.json").read_text()
POST = (FIXTURES / "open-to-work.txt").read_text()
HOST = "jobs.mission.example.org"


class FakeWeb:
    """Stands in for the network: answers robots.txt, the board page and the API from fixtures."""

    def __init__(self, robots: dict, fail: dict | None = None):
        self.robots, self.fail, self.calls = robots, fail or {}, []

    def __call__(self, url: str, payload=None, timeout: int = 25) -> str:
        self.calls.append((url, payload))
        for needle, error in self.fail.items():
            if needle in url:
                raise error
        if url.endswith("/robots.txt"):
            return self.robots[url.split("/")[2]]
        if "api.getro.com" in url:
            return API if payload["page"] == 0 else json.dumps({"results": {"jobs": [], "count": 3}})
        return PAGE


@pytest.fixture()
def web(monkeypatch):
    def install(robots: dict, fail: dict | None = None) -> FakeWeb:
        fake = FakeWeb(robots, fail)
        monkeypatch.setattr(boards, "fetch_text", fake)
        monkeypatch.setattr(boards, "_robots", {})
        monkeypatch.setattr(boards, "_last_request", {})
        return fake

    return install


ALLOW = "User-agent: *\nAllow: /\nCrawl-delay: 1\n"
DENY = "User-agent: *\nDisallow: /\n"


# --- Getro adapter ---------------------------------------------------------------------------


def test_page_fixture_parses_to_network_and_jobs() -> None:
    page = boards.parse_getro_page(PAGE)
    assert page["network_id"] == "4242"
    assert page["board_name"] == "Example Mission Network"
    assert page["total"] == 57
    assert len(page["jobs"]) == 3


def test_page_and_api_shapes_normalise_to_the_same_lead() -> None:
    from_page = [boards.normalise_getro_job(j, HOST, "Example Mission Network") for j in boards.parse_getro_page(PAGE)["jobs"]]
    from_api = [boards.normalise_getro_job(j, HOST, "Example Mission Network") for j in boards.parse_getro_api(API)["jobs"]]
    assert from_page == from_api
    lead = from_api[0]
    assert lead["employer"] == "Tidewater Climate Lab"
    assert lead["title"] == "Senior Backend Engineer"
    assert lead["url"].startswith("https://job-boards.greenhouse.io/")
    assert lead["board_url"] == f"https://{HOST}/companies/tidewater-climate-lab/jobs/700001-senior-backend-engineer"
    assert lead["work_mode"] == "remote"
    assert lead["pay"] == "USD 145,000-175,000 year"
    assert lead["org"]["topics"] == ["Climate"]
    assert lead["posted"] == "2026-02-17"
    assert lead["lead"] is True and lead["verified"] is False


def test_missing_pay_and_place_are_left_empty_not_guessed() -> None:
    leads = [boards.normalise_getro_job(j, HOST, "x") for j in boards.parse_getro_api(API)["jobs"]]
    assert leads[1]["pay"] == ""
    assert leads[1]["work_mode"] == "hybrid"
    # Getro reports on_site when a posting names no place at all. That is not evidence of an office job.
    assert leads[2]["location"] == "" and leads[2]["work_mode"] == "unknown"


def test_api_is_used_when_robots_allows_it(web) -> None:
    fake = web({HOST: ALLOW, "api.getro.com": ALLOW})
    result = boards.getro_board(HOST, ["backend"], sleep=lambda _s: None)
    assert result["ok"] and result["via"] == "getro api"
    assert len(result["leads"]) == 3
    posts = [(u, p) for u, p in fake.calls if p is not None]
    assert posts[0][0] == "https://api.getro.com/api/v2/collections/4242/search/jobs"
    assert posts[0][1] == {"hitsPerPage": 20, "page": 0, "filters": {"page": 0}, "query": "backend"}


def test_falls_back_to_the_board_page_when_robots_disallows_the_api(web) -> None:
    fake = web({HOST: ALLOW, "api.getro.com": DENY})
    result = boards.getro_board(f"https://{HOST}/jobs", ["backend", "backend"], sleep=lambda _s: None)
    assert result["ok"] and result["via"] == "board page"
    assert len(result["leads"]) == 3  # the same job seen in two searches is kept once
    assert not any(p is not None for _u, p in fake.calls), "nothing may be sent to the API"
    assert f"https://{HOST}/jobs?q=backend" in [u for u, _p in fake.calls]
    assert any("robots.txt at api.getro.com disallows" in n for n in result["notes"])
    assert any("read 3 of 57" in n for n in result["notes"])


def test_board_that_disallows_reading_is_not_read(web) -> None:
    fake = web({HOST: DENY, "api.getro.com": ALLOW})
    result = boards.getro_board(HOST, ["backend"], sleep=lambda _s: None)
    assert result["ok"] is False and "disallows" in result["reason"]
    assert [u for u, _p in fake.calls] == [f"https://{HOST}/robots.txt"]


def test_bot_check_in_place_of_robots_means_do_not_read(web) -> None:
    web({HOST: "<!DOCTYPE html><html><title>Security Check</title></html>"})
    ok, why = boards.allowed(f"https://{HOST}/jobs")
    assert ok is False and "could not be read" in why


def test_no_robots_file_allows_and_a_server_error_does_not(web) -> None:
    web({}, fail={"robots.txt": urllib.error.HTTPError("u", 404, "Not Found", None, None)})
    assert boards.allowed(f"https://{HOST}/jobs")[0] is True
    web({}, fail={"robots.txt": urllib.error.HTTPError("u", 503, "Unavailable", None, None)})
    assert boards.allowed(f"https://{HOST}/jobs")[0] is False


def test_crawl_delay_is_waited_between_requests(web) -> None:
    web({HOST: "User-agent: *\nAllow: /\nCrawl-delay: 4\n", "api.getro.com": DENY})
    waits: list[float] = []
    boards.getro_board(HOST, ["backend", "platform"], sleep=waits.append)
    assert len(waits) == 2 and all(3 < w <= 4 for w in waits)


def test_refused_board_is_reported_not_raised(web) -> None:
    web({HOST: ALLOW}, fail={f"{HOST}/jobs": urllib.error.HTTPError("u", 403, "Forbidden", None, None)})
    result = boards.getro_board(HOST, [], sleep=lambda _s: None)
    assert result["ok"] is False and "403" in result["reason"]


def test_a_page_that_is_not_a_getro_board_says_so() -> None:
    with pytest.raises(ValueError):
        boards.parse_getro_page("<html><body>Jobs</body></html>")


def test_saved_page_runs_without_the_network(tmp_path: Path, monkeypatch) -> None:
    def no_network(*_a, **_k):
        raise AssertionError("the network must not be used for a saved page")

    monkeypatch.setattr(boards, "fetch_text", no_network)
    out = tmp_path / "leads.json"
    assert boards.main(["--getro-page", str(FIXTURES / "getro_board_page.html"), "--host", HOST, "--out", str(out)]) == 0
    data = json.loads(out.read_text())
    assert data["coverage"]["leads"] == 3 and data["coverage"]["answered"][0]["via"] == "saved page"


# --- Preference extraction -------------------------------------------------------------------


def values(bucket) -> list[str]:
    return [i["value"] for i in bucket]


def test_post_yields_each_preference() -> None:
    prefs = preferences.extract(POST)
    assert values(prefs["mission"]) == ["climate", "education"]
    assert values(prefs["org_types"]) == ["nonprofit", "b corp"]
    assert prefs["mission_first"]["value"] is True
    assert values(prefs["work_type"]["want"]) == ["backend", "platform"]
    assert values(prefs["work_type"]["avoid"]) == ["frontend"]
    assert values(prefs["avoid"]) == ["crypto and web3", "gambling", "advertising tech"]
    assert values(prefs["location_order"]) == ["remote", "hybrid", "office"]
    assert values(prefs["stack"]["have"]) == ["Python", "PostgreSQL", "AWS"]
    assert values(prefs["stack"]["learnable"]) == ["Go", "Kubernetes"]
    assert values(prefs["values"]) == ["work-life balance", "pay transparency"]
    assert preferences.missing(prefs) == []


def test_every_preference_is_quoted_exactly_from_the_post() -> None:
    prefs = preferences.extract(POST)
    assert preferences.unquoted(prefs, POST) == []
    assert all(item["quote"] in POST for item in preferences.items(prefs))
    quote = prefs["work_type"]["avoid"][0]["quote"]
    assert quote == "I'm not looking for frontend-heavy roles."


def test_what_the_text_does_not_say_is_asked_not_assumed() -> None:
    prefs = preferences.extract("Senior engineer. I write Python.")
    assert prefs["mission"] == [] and prefs["location_order"] == [] and prefs["mission_first"] is None
    assert preferences.missing(prefs) == [
        "mission and values", "type of work", "things that must be avoided", "location order (remote, hybrid, office)"]
    text = preferences.render_criteria(prefs, "bio", "2026-03-02")
    assert "Not stated. Ask before assuming." in text


def test_ruled_out_location_is_not_in_the_order() -> None:
    prefs = preferences.extract("Remote or hybrid works. No on-site roles.")
    assert values(prefs["location_order"]) == ["remote", "hybrid"]
    assert values(prefs["location_avoid"]) == ["office"]


def test_the_word_go_is_not_the_go_language() -> None:
    prefs = preferences.extract("I go to the office happily and write Rust.")
    assert values(prefs["stack"]["have"]) == ["Rust"]


def test_criteria_file_is_appended_with_quotes(tmp_path: Path) -> None:
    criteria = tmp_path / "search-criteria.md"
    criteria.write_text("# Job Search Criteria\n\n## Role Types\n- Backend Engineer\n")
    out = tmp_path / "prefs.json"
    code = preferences.main([str(FIXTURES / "open-to-work.txt"), "--out", str(out), "--criteria", str(criteria),
                             "--source", "open-to-work post"])
    assert code == 0
    text = criteria.read_text()
    assert text.startswith("# Job Search Criteria\n\n## Role Types\n- Backend Engineer\n")
    assert "## Preferences (from open-to-work post" in text
    assert '1. remote — "Remote first, then hybrid, then office if it\'s in Portland."' in text
    assert '- Go — "I\'m still learning Go and Kubernetes."' in text
    assert json.loads(out.read_text())["not_stated"] == []


def test_a_link_is_refused_because_only_pasted_text_is_read(capsys) -> None:
    assert preferences.main(["https://www.linkedin.com/posts/example"]) == 2
    assert "paste" in capsys.readouterr().err


# --- Scoring and the eval case ---------------------------------------------------------------


def case_files(name: str) -> dict:
    """Read the `files:` blocks out of an eval case without a YAML library."""
    files, path, lines = {}, None, []
    for line in (ROOT / "evals" / "cases" / f"{name}.yaml").read_text().splitlines():
        if line.startswith("  - path: "):
            path, lines = line.split(": ", 1)[1], []
            files[path] = lines
        elif path and (line.startswith("      ") or not line.strip()):
            lines.append(line)
        elif path and not line.startswith("    content:"):
            path = None
    return {p: textwrap.dedent("\n".join(body)).strip("\n") + "\n" for p, body in files.items()}


@pytest.fixture(scope="module")
def case() -> dict:
    files = case_files("mission-open-to-work")
    prefs = preferences.extract(files["open-to-work.txt"])
    roles = json.loads(files["leads.json"])["postings"]
    facts = json.loads(files["company-facts.json"])
    return {"files": files, "prefs": prefs, "roles": roles, "facts": facts,
            "result": score_roles.rank_roles(roles, prefs, facts, top=5)}


def test_eval_case_uses_the_same_post_as_the_unit_fixture(case) -> None:
    assert case["files"]["open-to-work.txt"] == POST


def test_eval_top_five_are_mission_tagged(case) -> None:
    top = case["result"]["top"]
    assert len(top) == 5
    assert case["result"]["ranked_by"][0] == "mission"
    for role in top:
        mission = role["tags"]["mission"]
        assert mission["status"] == "match", role["employer"]
        assert mission["does"] != "not stated"
        assert mission["nonprofit"] in {"yes", "no", "unknown"} and mission["b_corp"] in {"yes", "no", "unknown"}
        assert "yes" in (mission["nonprofit"], mission["b_corp"]) or mission["matched"]
    assert {r["employer"] for r in top}.isdisjoint({"Harbor Pay", "Northwind Robotics", "Brightpath Ads"})


def test_eval_top_five_are_not_frontend_heavy(case) -> None:
    top = case["result"]["top"]
    for role in top:
        assert role["tags"]["work_type"]["status"] == "match", (role["employer"], role["tags"]["work_type"])
        assert "front" not in role["title"].lower()
    assert {r["employer"] for r in top}.isdisjoint({"Lantern Literacy", "Solstice Learning", "Riverbend Schools Fund"})
    excluded = {e["employer"]: e["reasons"] for e in case["result"]["excluded"]}
    assert any("work type" in r for r in excluded["Lantern Literacy"])
    assert any("work type" in r for r in excluded["Solstice Learning"])  # frontend work under a neutral title
    assert excluded["Brightpath Ads"] == ["must avoid: advertising tech"]


def test_every_role_has_one_tag_per_criterion_and_no_single_score(case) -> None:
    for role in case["result"]["top"] + case["result"]["more"]:
        assert set(role["tags"]) == {"mission", "work_type", "values", "location", "stack"}
        assert all(tag["label"] for tag in role["tags"].values())
        assert "score" not in role
    first = case["result"]["top"][0]
    assert first["employer"] == "Tidewater Climate Lab"
    assert [v["value"] for v in first["tags"]["values"]["matched"]] == ["pay transparency"]
    assert first["tags"]["location"]["status"] == "choice 1 of 3"
    assert first["tags"]["stack"]["have"] == ["Python", "PostgreSQL"]


def test_mission_tag_is_fact_with_unknown_where_nothing_was_read(case) -> None:
    tag = score_roles.mission_tag(case["roles"][1], case["prefs"], {})  # no facts file
    assert tag["nonprofit"] == "unknown" and tag["b_corp"] == "unknown"
    assert tag["does"] == "Education" and tag["status"] == "match"
    bare = score_roles.mission_tag({"employer": "Nobody Known", "title": "Engineer"}, case["prefs"], {})
    assert bare["status"] == "unknown" and bare["does"] == "not stated"
    b_corp = score_roles.mission_tag(case["roles"][9], case["prefs"], case["facts"])
    assert b_corp["b_corp"] == "yes" and b_corp["matched"] == ["b corp"] and "certified" in b_corp["b_corp_source"]


def test_without_mission_first_work_type_leads(case) -> None:
    prefs = json.loads(json.dumps(case["prefs"]))
    prefs["mission_first"] = None
    result = score_roles.rank_roles(case["roles"], prefs, case["facts"], top=5)
    assert result["ranked_by"][0] == "work type"
    assert "Harbor Pay" in {r["employer"] for r in result["top"]}


def test_page_shows_the_criteria_tags_and_the_ranking_order() -> None:
    build_page = load("build_page")
    brief = json.loads((ROOT / "examples" / "brief.example.json").read_text())
    page = build_page.build(brief)
    assert "Against your criteria" in page
    assert "Mission: no match with what you named. Does: warehouse robots." in page
    assert "Ranked by work type first" in page
    del brief["best_fits"][0]["criteria_tags"], brief["ranked_by"]
    assert "Against your criteria" not in build_page.build(brief)


def test_leads_are_flagged_as_unverified(case) -> None:
    for role in case["result"]["top"]:
        assert role["verified"] is False
        assert any("employer's own board" in line for line in role["check_first"])
