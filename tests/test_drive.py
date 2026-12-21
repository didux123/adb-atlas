"""The shared observe → next_step → execute loop (CLI `run` and the console)."""

from test_cli import StubDriver, StubRun, act

from adb_atlas.contract import MissingVariable, ResolvableSpec, Secret
from adb_atlas.drive import drive


def need(**kw):
    kw.setdefault("description", "d")
    return act("need_variable", missing=MissingVariable(**kw))


def collect():
    lines: list[tuple[str, bool]] = []
    return lines, lambda line, err=False: lines.append((line, err))


def test_on_need_values_are_provided_and_the_run_continues():
    run = StubRun([need(name="lieu"), act("done")])
    seen = []
    _, echo = collect()
    variables = {}

    def on_need(missing):
        seen.append(missing)
        return {"lieu": "Paris"}

    code = drive(run, StubDriver(), variables, on_need=on_need, echo=echo)
    assert code == 0 and run.finished == "done"
    assert seen[0].name == "lieu" and run.provided == {"lieu": "Paris"}
    assert variables == {"lieu": "Paris"}


def test_on_need_none_aborts_with_2():
    run = StubRun([need(name="lieu", description="où ?")])
    lines, echo = collect()
    code = drive(run, StubDriver(), {}, on_need=lambda m: None, echo=echo)
    assert code == 2 and run.finished == "aborted"
    assert ("missing variable: lieu où ?", True) in lines


def test_no_on_need_aborts_without_asking():
    run = StubRun([need(name="lieu")])
    assert drive(run, StubDriver(), {}, echo=collect()[1]) == 2


def test_declared_resolvable_secrecy_reaches_on_need():
    run = StubRun([need(name="pwd", kind="text"), act("done")])
    seen = []
    drive(
        run,
        StubDriver(),
        {},
        on_need=lambda m: (seen.append(m), {"pwd": Secret("x")})[1],
        resolvables=[ResolvableSpec(name="pwd", kind="password")],
        echo=collect()[1],
    )
    assert seen[0].secret is True


def test_should_stop_aborts_before_the_next_step():
    run = StubRun([act("tap"), act("tap"), act("done")])
    driver = StubDriver()
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 1  # stop after the first step

    code = drive(run, driver, {}, should_stop=should_stop, echo=collect()[1])
    assert run.finished == "aborted" and code == 130
    assert driver.executed == ["tap"]


def test_secret_values_masked_in_echo():
    run = StubRun([act("tap", reason="type s3cr3t"), act("done")])
    lines, echo = collect()
    drive(run, StubDriver(), {"p": Secret("s3cr3t")}, echo=echo)
    assert all("s3cr3t" not in line for line, _ in lines)


def test_stop_while_waiting_for_a_variable_says_stopped_by_user():
    run = StubRun([need(name="lieu", description="où ?")])
    lines, echo = collect()
    stopped = {"now": False}

    def on_need(missing):
        stopped["now"] = True  # the user pressed Stop during the pause (→ None)

    code = drive(
        run,
        StubDriver(),
        {},
        on_need=on_need,
        echo=echo,
        should_stop=lambda: stopped["now"],
    )
    assert code == 130 and run.finished == "aborted"
    texts = [line for line, _ in lines]
    assert "stopped by user" in texts
    assert not any(t.startswith("missing variable") for t in texts)


def test_should_stop_says_stopped_by_user():
    run = StubRun([act("tap"), act("done")])
    lines, echo = collect()
    drive(run, StubDriver(), {}, should_stop=lambda: True, echo=echo)
    assert ("stopped by user", False) in lines and run.finished == "aborted"
