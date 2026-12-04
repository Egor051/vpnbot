"""tests/nodeid_guard.py: a node id that carries a payload stops collection, loudly and briefly.

The guard runs for real in a nested pytest (pytester, in-process) on a throwaway test module,
so what is pinned is what a developer — or deploy.sh's Phase 1 — actually sees.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from nodeid_guard import MAX_NODEID_LEN, PREVIEW_LEN, pytest_collection_modifyitems

pytest_plugins = ["pytester"]
# `-p nodeid_guard` names a module this process has already imported (to re-export its hook), so
# pytest cannot assert-rewrite it again: expected here, not a finding.
pytestmark = pytest.mark.filterwarnings("ignore:Module already imported:pytest.PytestAssertRewriteWarning")

INNER = "test_inner.py"
# Everything of a node id but the parametrize id: "test_inner.py::test_it[" and "]".
FRAME = len(f"{INNER}::test_it[") + len("]")


def run_guard(pytester: pytest.Pytester, *args: str) -> pytest.RunResult:
    pytester.syspathinsert(str(Path(__file__).resolve().parent))  # `-p nodeid_guard` must import
    # no:asyncio: the nested run has no async test, and the plugin warns about an unset loop scope.
    return pytester.runpytest("-p", "nodeid_guard", "-p", "no:cacheprovider", "-p", "no:asyncio", *args)


def test_a_payload_in_the_node_id_stops_the_collection(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_inner="""
        import pytest

        @pytest.mark.parametrize("data", [b"x" * 9000])
        def test_it(data):
            raise AssertionError("must not run")
    """)
    result = run_guard(pytester)
    err = result.stderr.str()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert f"longer than {MAX_NODEID_LEN} characters" in err
    assert "ids" in err and "inside the test" in err, "the message says what to do"
    assert f"{INNER}::test_it[xxxx" in err and "x" * 100 in err, "it names the offender"
    assert "x" * (PREVIEW_LEN + 1) not in err, "...by its first characters only, never the whole id"
    assert len(err) < 2000
    assert "passed" not in result.stdout.str() and "failed" not in result.stdout.str(), "nothing ran"


def test_the_limit_is_on_the_node_id_not_a_character_more(pytester: pytest.Pytester) -> None:
    at_limit = "a" * (MAX_NODEID_LEN - FRAME)
    pytester.makepyfile(test_inner=f"""
        import pytest

        @pytest.mark.parametrize("n", [1], ids=[{at_limit!r}])
        def test_it(n):
            pass
    """)
    run_guard(pytester).assert_outcomes(passed=1)

    pytester.makepyfile(test_inner=f"""
        import pytest

        @pytest.mark.parametrize("n", [1], ids=[{at_limit + "a"!r}])
        def test_it(n):
            pass
    """)
    result = run_guard(pytester)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert f"[{MAX_NODEID_LEN + 1} chars]" in result.stderr.str()


def test_explicit_ids_keep_a_big_payload_out_of_the_node_id(pytester: pytest.Pytester) -> None:
    """The remedy the message names: the same 9000-byte argument, with an id, collects and runs."""
    pytester.makepyfile(test_inner="""
        import pytest

        @pytest.mark.parametrize("data", [pytest.param(b"x" * 9000, id="big")])
        def test_it(data):
            assert len(data) == 9000
    """)
    run_guard(pytester).assert_outcomes(passed=1)


def test_a_deselected_offender_is_still_one(pytester: pytest.Pytester) -> None:
    """Collecting spends the memory, so `-k` must not hide an item from the guard."""
    pytester.makepyfile(test_inner="""
        import pytest

        @pytest.mark.parametrize("data", [b"x" * 9000])
        def test_it(data):
            pass

        def test_other():
            pass
    """)
    result = run_guard(pytester, "-k", "test_other")
    assert result.ret == pytest.ExitCode.USAGE_ERROR


def test_many_offenders_are_counted_and_only_a_few_named(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_inner="""
        import pytest

        @pytest.mark.parametrize("data", [b"x" * (9000 + i) for i in range(8)])
        def test_it(data):
            pass
    """)
    err = run_guard(pytester).stderr.str()
    assert "8 collected test(s)" in err and "... and 3 more" in err
    assert err.count("chars]") == 5
    assert len(err) < 3000


def test_the_guard_is_live_in_this_very_run(request: pytest.FixtureRequest) -> None:
    """tests/conftest.py must keep exporting the hook, or the guard is a dead module."""
    plugins = request.config.pluginmanager.get_plugins()
    assert any(getattr(p, "pytest_collection_modifyitems", None) is pytest_collection_modifyitems for p in plugins)
    assert max(len(item.nodeid) for item in request.session.items) <= MAX_NODEID_LEN
