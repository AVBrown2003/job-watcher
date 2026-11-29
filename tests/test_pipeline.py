import json

from job_watcher import pipeline


def row(pid, **kw):
    base = {"posting_id": pid, "employer": "E", "title": "T", "location": "L", "url": "u",
            "in_role": False, "first_run": False, "first_seen": "2026-01-01",
            "status": "open", "removed_date": ""}
    base.update(kw)
    return base


JOB = b'{"jobs": [{"id": 1, "title": "T", "absolute_url": "u"}]}'


def test_status_counts(monkeypatch):
    monkeypatch.setattr(pipeline.build, "raw_files", lambda: {"2026-01-01": {}, "2026-01-02": {}})
    rows = [
        row("a", first_run=True),
        row("b", first_seen="2026-01-02"),
        row("c", first_seen="2026-01-02", first_run=True),
        row("d", status="removed", removed_date="2026-01-02"),
    ]
    results = [{"name": "s", "ok": True, "count": 3, "error": "ignored"}]
    st = pipeline.make_status(rows, results, "2026-01-02T09:00:00Z", "2026-01-02")
    assert st["days_with_success"] == 2 and st["first_run_date"] == "2026-01-01"
    assert st["open"] == 3 and st["new_today"] == 1 and st["removed_today"] == 1
    assert st["sources"] == [{"name": "s", "ok": True, "count": 3}]


def test_status_sources_sorted_by_postings_listed():
    results = [{"name": "b", "ok": True, "count": 5}, {"name": "z", "ok": False, "count": 0},
               {"name": "a", "ok": True, "count": 5}, {"name": "c", "ok": True, "count": 9}]
    st = pipeline.make_status([], results, "2026-01-02T09:00:00Z", "2026-01-02")
    assert [x["name"] for x in st["sources"]] == ["c", "a", "b", "z"]


def test_issue_body_lists_new_and_removed_with_links():
    rows = [row("a", first_seen="2026-01-02", title="New Job", url="https://x/a"),
            row("b", status="removed", removed_date="2026-01-02", title="Gone", url="https://x/b")]
    st = {"run_time": "t", "open": 1, "sources": [{"name": "s", "ok": False, "count": 0}]}
    body = pipeline.issue_parts(rows, "2026-01-02", st)[0]
    assert "[New Job](https://x/a)" in body and "[Gone](https://x/b)" in body
    assert "Sources that failed today: s" in body


def test_issue_body_with_no_changes():
    body, = pipeline.issue_parts([], "2026-01-02", {"run_time": "t", "open": 0, "sources": []})
    assert body.count("- none") == 2


def test_failed_source_does_not_stop_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.build, "RAW_DIR", tmp_path)

    def fake_fetch(src):
        if src.name == "sofi":
            raise RuntimeError("boom")
        return JOB

    monkeypatch.setattr(pipeline.sources, "fetch", fake_fetch)
    keep = [s for s in pipeline.sources.SOURCES if s.name in ("sofi", "betterment")]
    monkeypatch.setattr(pipeline.sources, "SOURCES", keep)
    results = pipeline.run_sources("2026-01-01")
    by = {r["name"]: r for r in results}
    assert by["sofi"]["ok"] is False and by["betterment"]["ok"] is True
    assert (tmp_path / "2026-01-01" / "betterment.json.gz").exists()
    assert not (tmp_path / "2026-01-01" / "sofi.json.gz").exists()


def test_second_run_replaces_the_days_raw_files(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline.build, "RAW_DIR", tmp_path)
    one = pipeline.sources.SOURCES[:1]
    monkeypatch.setattr(pipeline.sources, "SOURCES", one)
    monkeypatch.setattr(pipeline.sources, "fetch", lambda s: JOB)
    pipeline.run_sources("2026-01-01")
    assert (tmp_path / "2026-01-01" / f"{one[0].name}.json.gz").exists()

    def broken(s):
        raise RuntimeError("down")

    monkeypatch.setattr(pipeline.sources, "fetch", broken)
    pipeline.run_sources("2026-01-01")
    assert not (tmp_path / "2026-01-01" / f"{one[0].name}.json.gz").exists()


def test_huge_diff_lists_every_posting_across_body_and_comments():
    rows = [{"first_seen": "2026-01-02", "first_run": False, "removed_date": "2026-01-02",
             "in_role": i % 50 == 0, "employer": "E", "title": f"Job {i} " + "x" * 60,
             "url": f"https://example.com/{i}/" + "y" * 80, "location": "Austin, TX"}
            for i in range(3000)]
    parts = pipeline.issue_parts(rows, "2026-01-02", {"run_time": "t", "open": 1, "sources": []})
    assert len(parts) > 1
    assert all(len(p) < 65536 for p in parts)
    assert all(p.startswith(pipeline.MORE_MARK) for p in parts[1:])
    assert "continues in the comments" in parts[0]
    listed = [line for p in parts for line in p.split("\n") if line.startswith("- ")]
    assert len(listed) == 6000      # every new and every removed posting, none cut
    for i in (0, 1500, 2999):
        assert sum(f"https://example.com/{i}/" in line for line in listed) == 2


def fake_gh(monkeypatch, open_issues, old_comment_ids=""):
    calls = []

    def run(*args, check=True, stdin=None):
        calls.append((args, stdin))
        if args[:2] == ("issue", "list"):
            return json.dumps(open_issues)
        if args[:2] == ("issue", "create"):
            return "https://github.com/o/r/issues/8\n"
        if args[0] == "api" and "--paginate" in args:
            return old_comment_ids
        return ""

    monkeypatch.setattr(pipeline, "gh", run)
    return calls


def test_new_day_opens_issue_closes_previous_and_posts_overflow(monkeypatch):
    calls = fake_gh(monkeypatch, [{"number": 7, "title": "2026-01-01"}])
    pipeline.update_issues("2026-01-02", ["body", "more 1", "more 2"])
    assert [a[:3] for a, _ in calls[1:]] == [
        ("issue", "create", "--title"), ("issue", "close", "7"),
        ("issue", "comment", "8"), ("issue", "comment", "8")]
    assert [s for _, s in calls[-2:]] == ["more 1", "more 2"]


def test_second_run_same_day_replaces_overflow_comments(monkeypatch):
    calls = fake_gh(monkeypatch, [{"number": 8, "title": "2026-01-02"}], "11\n12\n")
    pipeline.update_issues("2026-01-02", ["body", "more"])
    done = [a for a, _ in calls]
    assert not any(a[:2] == ("issue", "create") for a in done)
    assert [a[-1] for a in done if "DELETE" in a] == [
        "repos/{owner}/{repo}/issues/comments/11", "repos/{owner}/{repo}/issues/comments/12"]
    assert done[-1][:3] == ("issue", "comment", "8")
