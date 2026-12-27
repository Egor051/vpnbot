"""tests/conftest.py's collection guard: a node id that carries a payload stops collection.

The guard runs for real: a child pytest (pytester, a subprocess) loads the suite's own
conftest by path — the way tests/test_network_guard.py does — and collects a throwaway test
module, so what is pinned is what a developer, or deploy.sh's Phase 1, actually sees.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from conftest import MAX_NODEID_LEN, NODEID_PREVIEW_LEN, pytest_collection_modifyitems

pytest_plugins = ["pytester"]

CONFTEST = Path(__file__).resolve().with_name("conftest.py")
INNER = "test_inner.py"
# Everything of a node id but the parametrize id: "test_inner.py::test_it[" and "]".
FRAME = len(f"{INNER}::test_it[") + len("]")


def run_guard(pytester: pytest.Pytester, source: str, *args: str) -> pytest.RunResult:
    """Collect `source` in a child pytest that wears the suite's conftest hook and nothing else."""
    pytester.makeconftest(f"""
        import importlib.util
        import sys

        _spec = importlib.util.spec_from_file_location("vpnbot_suite_conftest", {str(CONFTEST)!r})
        _suite = importlib.util.module_from_spec(_spec)
        sys.modules[_spec.name] = _suite
        _spec.loader.exec_module(_suite)
        pytest_collection_modifyitems = _suite.pytest_collection_modifyitems
    """)
    pytester.makepyfile(test_inner=textwrap.dedent(source))
    return pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)


def test_a_payload_in_the_node_id_stops_the_collection(pytester: pytest.Pytester) -> None:
    result = run_guard(pytester, """
        import pytest

        @pytest.mark.parametrize("data", [b"x" * 9000])
        def test_it(data):
            raise AssertionError("must not run")
    """)
    err = result.stderr.str()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert f"longer than {MAX_NODEID_LEN} characters" in err
    assert "ids" in err and "inside the test" in err, "the message says what to do"
    assert f"{INNER}::test_it[xxxx" in err and "x" * 100 in err, "it names the offender"
    assert "x" * (NODEID_PREVIEW_LEN + 1) not in err, "...by its first characters only, never the whole id"
    assert len(err) < 2000
    assert "passed" not in result.stdout.str() and "failed" not in result.stdout.str(), "nothing ran"


def test_the_limit_is_on_the_node_id_not_a_character_more(pytester: pytest.Pytester) -> None:
    at_limit = "a" * (MAX_NODEID_LEN - FRAME)
    template = """
        import pytest

        @pytest.mark.parametrize("n", [1], ids=[{id!r}])
        def test_it(n):
            pass
    """
    run_guard(pytester, template.format(id=at_limit)).assert_outcomes(passed=1)

    result = run_guard(pytester, template.format(id=at_limit + "a"))
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert f"[{MAX_NODEID_LEN + 1} chars]" in result.stderr.str()


def test_explicit_ids_keep_a_big_payload_out_of_the_node_id(pytester: pytest.Pytester) -> None:
    """The remedy the message names: the same 9000-byte argument, with an id, collects and runs."""
    run_guard(pytester, """
        import pytest

        @pytest.mark.parametrize("data", [pytest.param(b"x" * 9000, id="big")])
        def test_it(data):
            assert len(data) == 9000
    """).assert_outcomes(passed=1)


def test_a_deselected_offender_is_still_one(pytester: pytest.Pytester) -> None:
    """Collecting spends the memory, so `-k` must not hide an item from the guard."""
    result = run_guard(pytester, """
        import pytest

        @pytest.mark.parametrize("data", [b"x" * 9000])
        def test_it(data):
            pass

        def test_other():
            pass
    """, "-k", "test_other")
    assert result.ret == pytest.ExitCode.USAGE_ERROR


def test_many_offenders_are_counted_and_only_a_few_named(pytester: pytest.Pytester) -> None:
    err = run_guard(pytester, """
        import pytest

        @pytest.mark.parametrize("data", [b"x" * (9000 + i) for i in range(8)])
        def test_it(data):
            pass
    """).stderr.str()
    assert "8 collected test(s)" in err and "... and 3 more" in err
    assert err.count("chars]") == 5
    assert len(err) < 3000


def test_the_guard_is_live_in_this_very_run(request: pytest.FixtureRequest) -> None:
    """The hook must stay registered from tests/conftest.py, or the guard is dead code."""
    impls = request.config.pluginmanager.hook.pytest_collection_modifyitems.get_hookimpls()
    assert any(impl.function is pytest_collection_modifyitems for impl in impls)
    assert max(len(item.nodeid) for item in request.session.items) <= MAX_NODEID_LEN


@pytest.mark.parametrize(("args", "kept"), [pytest.param([], 1, id="only-their-number"), pytest.param(["-rA"], 20, id="asked-for")])
def test_the_reports_of_passed_tests_do_not_pile_up(pytester: pytest.Pytester, args: list[str], kept: int) -> None:
    """Three reports a test, 2 KB each, until the end of the run: over 20 MB for this suite. Only
    their number is printed, so only that stays; a failed test keeps its whole report."""
    pytester.makeconftest(f"""
        import importlib.util
        import sys

        _spec = importlib.util.spec_from_file_location("vpnbot_suite_conftest", {str(CONFTEST)!r})
        _suite = importlib.util.module_from_spec(_spec)
        sys.modules[_spec.name] = _suite
        _spec.loader.exec_module(_suite)
        pytest_sessionstart = _suite.pytest_sessionstart
    """)
    pytester.makepyfile(test_inner=textwrap.dedent(f"""
        import pytest

        @pytest.mark.parametrize("n", range(20))
        def test_fine(n):
            pass

        def test_bad():
            assert 1 == 2

        def test_what_is_kept(request):
            stats = request.config.pluginmanager.get_plugin("terminalreporter").stats
            assert len(stats["passed"]) == 20 and len({{id(r) for r in stats["passed"]}}) == {kept}
            assert len(stats["failed"]) == 1
    """))
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)
    result.assert_outcomes(passed=21, failed=1)
    assert "assert 1 == 2" in result.stdout.str()
