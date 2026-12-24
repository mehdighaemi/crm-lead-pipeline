"""Light load: 240 unique leads, 20 concurrent submitters, local mocks.
Numbers are machine-dependent; the report records the actual run."""
import statistics
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.helpers import make_stack

RESULT = {}


class TestLoad(unittest.TestCase):
    def test_240_leads_20_concurrent(self):
        mock, pipeline, _ = make_stack()
        try:
            def one(i):
                t0 = time.perf_counter()
                status, body = pipeline.submit({
                    "name": f"Lead {i}", "email": f"lead{i}@load.example",
                    "phone": f"+1415555{i:04d}", "company": f"Co {i}",
                    "source": "load-test", "budget": "$3,000",
                    "message": "We want to buy, pricing please, start in 10 days."})
                return status, time.perf_counter() - t0
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=20) as pool:
                results = list(pool.map(one, range(240)))
            elapsed = time.perf_counter() - t0
            statuses = [s for s, _ in results]
            latencies = sorted(d for _, d in results)
            RESULT.update({
                "leads": 240, "concurrency": 20,
                "errors": sum(1 for s in statuses if s != 200),
                "elapsed_s": round(elapsed, 3),
                "req_per_s": round(240 / elapsed, 1),
                "p50_ms": round(statistics.median(latencies) * 1000, 1),
                "p95_ms": round(latencies[int(0.95 * len(latencies)) - 1] * 1000, 1),
                "contacts": len(mock.state.contacts),
                "deals": len(mock.state.deals),
                "records": len(mock.state.records),
            })
            self.assertEqual(RESULT["errors"], 0)
            self.assertEqual(RESULT["contacts"], 240)
            self.assertEqual(RESULT["deals"], 240)
            self.assertEqual(RESULT["records"], 240)
        finally:
            mock.stop()

    def test_concurrent_duplicates_create_one_contact(self):
        mock, pipeline, _ = make_stack()
        try:
            from tests.helpers import HOT_LEAD
            with ThreadPoolExecutor(max_workers=10) as pool:
                results = list(pool.map(lambda _: pipeline.submit(HOT_LEAD), range(10)))
            self.assertEqual(len(mock.state.contacts), 1)
            self.assertEqual(len(mock.state.deals), 1)
            self.assertTrue(all(s == 200 for s, _ in results))
        finally:
            mock.stop()


    def test_concurrent_same_idempotency_key_processes_once(self):
        mock, pipeline, _ = make_stack()
        try:
            from tests.helpers import HOT_LEAD
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(
                    lambda _: pipeline.submit(HOT_LEAD,
                                              idempotency_key="conc-key-12345"),
                    range(8)))
            self.assertTrue(all(s == 200 for s, _ in results))
            self.assertEqual(sum(1 for _, b in results if b.get("replayed")), 7)
            self.assertEqual(len(mock.state.contacts), 1)
        finally:
            mock.stop()


if __name__ == "__main__":
    unittest.main()
