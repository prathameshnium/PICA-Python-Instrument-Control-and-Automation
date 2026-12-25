"""The CI split must hand every test file to exactly one machine."""

import collections

import pytest

from tests import shard_test_support as shards


@pytest.mark.parametrize("parts", [1, 2, 3, 4, 7])
def test_every_file_belongs_to_exactly_one_part(parts):
    files = shards.list_test_files()
    assert "test_shard_support.py" in files and len(files) > 100
    kept = collections.Counter()
    for part in range(1, parts + 1):
        left_out = shards.files_of_other_parts(f"{part}/{parts}")
        assert left_out <= set(files)
        kept.update(set(files) - left_out)
    assert kept == collections.Counter(files)


def test_a_new_file_is_picked_up_without_being_listed(tmp_path):
    for name in ("test_a.py", "b_test.py", "helper.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "test_c.py").write_text("", encoding="utf-8")
    left_out = [shards.files_of_other_parts(f"{n}/2", tmp_path) for n in (1, 2)]
    assert left_out[0] | left_out[1] == {"test_a.py", "b_test.py", "sub/test_c.py"}
    assert not left_out[0] & left_out[1]


@pytest.mark.parametrize("text", ["", "0/2", "3/2", "1", "1/0", "a/b", "1/2/3", " 1/2"])
def test_a_wrong_setting_is_an_error(text):
    with pytest.raises(ValueError):
        shards.parse_shard(text)


def _write(folder, name, *files):
    (folder / name).mkdir(parents=True)
    cases = "".join(f'<testcase file="{f}" name="t"/>' for f in files)
    (folder / name / "junit.xml").write_text(
        f"<testsuites><testsuite>{cases}</testsuite></testsuites>", encoding="utf-8")


FULL = "tests/test_a.py: 2\ntests/test_b.py: 1\n\n3 tests collected in 0.1s\n"


def _problems(folder, jobs=1):
    return shards.find_problems(shards.read_collected(FULL),
                                shards.read_results(folder), jobs)


def test_check_accepts_a_complete_split(tmp_path):
    _write(tmp_path, "win-3.10-part1of2", "tests\\test_a.py", "tests\\test_a.py")
    _write(tmp_path, "win-3.10-part2of2", "tests/test_b.py")
    assert _problems(tmp_path) == []
    assert _problems(tmp_path, jobs=2)      # a whole job is missing


def test_check_reports_a_lost_test_a_lost_part_and_a_double_run(tmp_path):
    a, b = "tests/test_a.py", "tests/test_b.py"
    _write(tmp_path / "lost", "win-part1of2", a)
    _write(tmp_path / "lost", "win-part2of2", b)
    _write(tmp_path / "part", "win-part1of2", a, a)
    _write(tmp_path / "twice", "win-part1of2", a, a, b)
    _write(tmp_path / "twice", "win-part2of2", b)
    _write(tmp_path / "swap", "win-part1of2", a, b)
    _write(tmp_path / "swap", "win-part2of2", a)
    assert any("test_a.py ran 1 tests, expected 2" in p for p in _problems(tmp_path / "lost"))
    assert any("parts [1] of 2" in p for p in _problems(tmp_path / "part"))
    assert any("test_b.py ran 2 tests" in p for p in _problems(tmp_path / "twice"))
    assert any("more than one part" in p for p in _problems(tmp_path / "swap"))
    assert shards.find_problems({}, {}, 0)


def test_a_file_that_skips_itself_on_import_is_not_counted(tmp_path):
    a, b = "tests/test_a.py", "tests/test_b.py"
    _write(tmp_path, "win-part1of1", a, a, b)
    path = tmp_path / "win-part1of1" / "junit.xml"
    skipped = ('<testcase file="tests/test_c.py" name="tests.test_c">'
               '<skipped message="collection skipped"/></testcase></testsuite>')
    path.write_text(path.read_text(encoding="utf-8").replace("</testsuite>", skipped),
                    encoding="utf-8")
    assert _problems(tmp_path) == []
