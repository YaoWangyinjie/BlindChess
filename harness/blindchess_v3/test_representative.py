"""The pilot must run its frozen pairs without accidental task-condition products."""
from collections import Counter
import unittest

from .representative import make_jobs
from .run import DATA, load_suite


class RepresentativeTests(unittest.TestCase):
    def test_exact_matrix_and_call_bounds(self):
        cases, _ = load_suite(DATA)
        jobs = make_jobs(cases)
        self.assertEqual(len(jobs), 50)
        self.assertEqual(len({j["job_id"] for j in jobs}), 50)
        self.assertEqual(Counter(j["scenario"] for j in jobs),
                         {"continuous_state": 16, "memory": 18, "cross_handoff": 4, "branch_planning": 12})
        self.assertEqual(jobs, make_jobs(cases))
        self.assertTrue(all(j["max_model_calls"] <= 192 for j in jobs))
        self.assertTrue(all(j["condition"] == "handoff" for j in jobs if j["scenario"] == "cross_handoff"))
        self.assertTrue(all(j["condition"] != "handoff" for j in jobs if j["scenario"] == "branch_planning"))


if __name__ == "__main__":
    unittest.main()
