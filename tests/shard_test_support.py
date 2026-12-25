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

# Run time in seconds of the slow files on GitHub (Windows mean, 25 Dec 2026,
# from the results-* artifacts of a test run), only used to give every machine
# about the same amount of work. A wrong or missing number costs a little time
# and can never lose a test. Names that no longer exist are ignored.
SECONDS = {
    "test_link_retry.py": 191,
    "test_ppms_master_worker_sim.py": 185,
    "test_ccr_dead_bus_shutdown.py": 99,
    "test_ccr_rows_kept.py": 98,
    "test_gui_windows_open_for_real.py": 92,
    "test_launcher_v2_search_hover_regressions.py": 66,
    "test_step_frequency_scan_ccr_alphaan.py": 54,
    "test_step_frequency_scan_ccr_e4980a.py": 54,
    "test_freq_scan_alphaan_yaxis.py": 49,
    "test_handle_methods.py": 41,
    "test_scpi_manual_conformance.py": 31,
    "test_gui_portability.py": 29,
    "test_cryocon_safety.py": 26,
    "test_repo_wide_guards.py": 26,
    "test_ccr_modules.py": 25,
    "test_cv_alphaan.py": 23,
    "test_temprature_scan_passive_alphaan.py": 23,
    "test_iv_gui_end_to_end.py": 21,
    "test_full_stack_simulation.py": 19,
    "test_memristor_retention.py": 19,
    "test_temprature_scan_passive_l340_alphaan.py": 19,
    "test_t_control_ccr_controller_modes.py": 18,
    "test_time_scan_dielectric_e4980a.py": 18,
    "test_fscan_against_references.py": 16,
    "test_module_workbench.py": 16,
    "test_novocontrol_safety.py": 16,
    "test_cryocon_curve_loader.py": 14,
    "test_lab_run_fixes_regression.py": 14,
    "test_temprature_scan_ccr_alphaan.py": 14,
    "test_heater_safety_audit.py": 11,
    "test_memristor_sweep_error_logging.py": 11,
    "test_package_integrity.py": 11,
    "test_temprature_scan_ccr_e4980a.py": 11,
    "test_parameter_api_runner.py": 10,
    "test_temprature_scan_passive_cc34_alphaan.py": 10,
    "test_console_log.py": 9,
    "test_cv_ke4980a.py": 9,
    "test_memristor_endurance.py": 9,
    "test_memristor_sweep.py": 9,
    "test_temprature_scan_passive_ccr_alphaan.py": 9,
    "test_audit_wave4_opus_blockers_k6517b.py": 8,
    "test_bus_agnostic_addresses.py": 8,
    "test_delta_k6221_recovery.py": 8,
    "test_step_frequency_scan_alphaan.py": 8,
    "test_step_frequency_scan_l340_alphaan.py": 8,
    "test_visa_instrument_scanner.py": 8,
}
OTHER_FILES_SECONDS = 1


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
