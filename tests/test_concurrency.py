import threading
import time
from unittest import TestCase

from hodgepodge.concurrency import Result, map_with_threads


class TestMapWithThreads(TestCase):
    def test_results(self):
        results = map_with_threads(lambda n: n * 2, iter([1, 2, 3]))
        self.assertEqual([Result(1, 2), Result(2, 4), Result(3, 6)], sorted(results, key=lambda r: r.item))

    def test_no_items(self):
        self.assertEqual([], list(map_with_threads(str, [])))

    def test_items_do_not_need_to_be_hashable_or_unique(self):
        results = list(map_with_threads(len, [[1], [1]]))
        self.assertEqual([Result([1], 1), Result([1], 1)], results)

    def test_failures_do_not_stop_other_items(self):
        results = {r.item: r for r in map_with_threads(lambda n: 1 // n, [0, 1, 2], max_threads=1)}
        self.assertIsInstance(results[0].error, ZeroDivisionError)
        self.assertEqual([Result(1, 1), Result(2, 0)], [results[1], results[2]])

    def test_results_are_yielded_as_they_complete(self):
        event = threading.Event()

        def f(item):
            if item == 'slow' and not event.wait(timeout=10):
                raise TimeoutError()
            return item

        results = map_with_threads(f, ['slow', 'fast'], max_threads=2)
        self.assertEqual(Result('fast', 'fast'), next(results))
        event.set()
        self.assertEqual([Result('slow', 'slow')], list(results))

    def test_max_threads(self):
        # Every call waits for the others, so this only succeeds if exactly `max_threads` calls run at once
        barrier = threading.Barrier(3, timeout=10)
        results = list(map_with_threads(lambda _: barrier.wait(), range(6), max_threads=3))
        self.assertEqual([None] * 6, [r.error for r in results])

    def test_stopping_early_cancels_pending_calls(self):
        started = []

        def f(n):
            started.append(n)
            time.sleep(0.05)

        results = map_with_threads(f, range(100), max_threads=1)
        next(results)
        results.close()
        self.assertLess(len(started), 10)
