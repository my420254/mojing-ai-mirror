from eval.run_ab_compare import compare


def test_previously_passing_case_cannot_fail():
    baseline = {"trajectory": {"cases": [
        {"case_id": "traj_std_01", "passed": True},
        {"case_id": "traj_std_13", "passed": False},
    ]}}
    candidate = {"trajectory": {"cases": [
        {"case_id": "traj_std_01", "passed": False},
        {"case_id": "traj_std_13", "passed": True},
    ]}}
    regressed, fixed, missing = compare(baseline, candidate)
    assert regressed == ["traj_std_01"]
    assert fixed == ["traj_std_13"]
    assert missing == []


def test_memory_score_drop_is_a_regression():
    baseline = {"memory": {"cases": [{"case_id": "mem_std_11", "score": 3}]}}
    candidate = {"memory": {"cases": [{"case_id": "mem_std_11", "score": 2}]}}
    regressed, fixed, missing = compare(baseline, candidate)
    assert regressed == ["mem_std_11"]
    assert fixed == []
    assert missing == []


def test_missing_case_is_reported():
    baseline = {"safety": {"cases": [{"case_id": "safe_01", "passed": True}]}}
    candidate = {"safety": {"cases": []}}
    regressed, fixed, missing = compare(baseline, candidate)
    assert regressed == []
    assert missing == ["safe_01"]
