"""Split the test suite over several CI machines, and prove nothing was lost.

CI sets PICA_TEST_SHARD="1/3" on the first of three machines, "2/3" on the
second and so on; tests/conftest.py then collects only the files that belong
to that part. Whole files are dealt out, so the tests inside a file always run
together. Without the variable (any normal local run) every file is collected.

After all parts have finished CI runs

    python tests/shard_test_support.py collected.txt results/ 7

which compares what the parts really ran with a full, unsplit collection and
fails if a single test is missing or ran twice (7 = number of split jobs).
"""

import collections
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent

# Rough run time in seconds of the slow files, only used to give every machine
# about the same amount of work. A wrong or missing number costs a little time
# and can never lose a test. Names that no longer exist are ignored.
SECONDS = {
    "test_ppms_master_worker_sim.py": 551,
    "test_gui_windows_open_for_real.py": 180,
    "test_freq_scan_alphaan_yaxis.py": 174,
    "test_link_retry.py": 164,
    "test_ccr_rows_kept.py": 132,
    "test_handle_methods.py": 113,
    "test_ccr_dead_bus_shutdown.py": 103,
    "test_gui_portability.py": 82,
    "test_launcher_v2_search_hover_regressions.py": 60,
    "test_scpi_manual_conformance.py": 57,
    "test_step_frequency_scan_ccr_alphaan.py": 53,
    "test_step_frequency_scan_ccr_e4980a.py": 52,
    "test_repo_wide_guards.py": 39,
    "test_parameter_api_runner.py": 36,
    "test_cryocon_safety.py": 34,
    "test_package_integrity.py": 32,
    "test_ccr_modules.py": 30,
    "test_bus_agnostic_addresses.py": 27,
    "test_console_log.py": 26,
    "test_temprature_scan_passive_alphaan.py": 25,
    "test_cv_alphaan.py": 24,
    "test_visa_instrument_scanner.py": 24,
    "test_freq_scan_e4980a_yaxis.py": 23,
    "test_novocontrol_safety.py": 22,
}
OTHER_FILES_SECONDS = 4


def parse_shard(text):
    """"2/3" -> (2, 3). Anything else is an error, never "run nothing"."""
    match = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", text)
    if not match or int(match[1]) > int(match[2]):
        raise ValueError(f"PICA_TEST_SHARD must look like 1/3, got {text!r}")
    return int(match[1]), int(match[2])


def list_test_files(tests_dir=TESTS_DIR):
    """Every file pytest takes tests from, relative to tests/, in a fixed order."""
    return sorted({path.relative_to(tests_dir).as_posix()
                   for pattern in ("test_*.py", "*_test.py")
                   for path in Path(tests_dir).rglob(pattern)})


def assign(files, parts):
    """{file: part number}. Slowest first, each to the least loaded part."""
    load = [0] * parts
    owner = {}
    for name in sorted(files, key=lambda f: (-SECONDS.get(f, OTHER_FILES_SECONDS), f)):
        part = load.index(min(load))
        load[part] += SECONDS.get(name, OTHER_FILES_SECONDS)
        owner[name] = part + 1
    return owner


def files_of_other_parts(text, tests_dir=TESTS_DIR):
    """The test files that a machine with this PICA_TEST_SHARD leaves out."""
    part, parts = parse_shard(text)
    owner = assign(list_test_files(tests_dir), parts)
    return {name for name, number in owner.items() if number != part}


# ---- the check after all parts have finished -----------------------------

def _short(path):
    """Path below tests/, the same on Windows and Linux."""
    if not path:
        raise ValueError("a test result names no file: the parts must run "
                         "with -o junit_family=legacy")
    return path.replace("\\", "/").split("tests/", 1)[-1]


def read_collected(text):
    """Counts per file from "pytest --collect-only -qq"."""
    return {_short(name): int(count) for name, count
            in re.findall(r"^(\S+\.py): (\d+)$", text, re.M)}


def read_results(folder):
    """{job: {part: Counter(tests per file)}} from <job>-part<N>of<M>/*.xml."""
    jobs = collections.defaultdict(dict)
    for path in sorted(Path(folder).glob("*/*.xml")):
        match = re.fullmatch(r"(.+)-part(\d+)of(\d+)", path.parent.name)
        if not match:
            raise ValueError(f"unexpected result folder {path.parent.name}")
        # A file that skips itself while being imported leaves one record but
        # has no tests, so it does not count (the full collection agrees).
        counts = collections.Counter(
            _short(case.get("file")) for case in ET.parse(path).iter("testcase")
            if case.find("skipped[@message='collection skipped']") is None)
        jobs[match[1], int(match[3])][int(match[2])] = counts
    return jobs


def find_problems(collected, jobs, expected_jobs):
    """Every way in which the parts differ from one full run, as text."""
    problems = []
    if not collected:
        problems.append("the full collection is empty")
    if len(jobs) != expected_jobs:
        problems.append(f"results of {len(jobs)} jobs, expected {expected_jobs}")
    for (job, parts), results in sorted(jobs.items()):
        if sorted(results) != list(range(1, parts + 1)):
            problems.append(f"{job}: parts {sorted(results)} of {parts} reported")
        ran = sum(results.values(), collections.Counter())
        for name in sorted(set(collected) | set(ran)):
            if ran[name] != collected.get(name, 0):
                problems.append(f"{job}: {name} ran {ran[name]} tests, "
                                f"expected {collected.get(name, 0)}")
            if sum(name in counts for counts in results.values()) > 1:
                problems.append(f"{job}: {name} ran in more than one part")
    return problems


def main(argv):
    collected_file, folder, expected_jobs = argv
    collected = read_collected(Path(collected_file).read_text(encoding="utf-8"))
    jobs = read_results(folder)
    print(f"full collection: {sum(collected.values())} tests in {len(collected)} files")
    for (job, _parts), results in sorted(jobs.items()):
        per_part = [sum(results[part].values()) for part in sorted(results)]
        print(f"{job}: {' + '.join(map(str, per_part))} = {sum(per_part)}")
    problems = find_problems(collected, jobs, int(expected_jobs))
    print("\n".join(problems) or "every test ran exactly once in every job")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
