from unittest import TestCase

from hodgepodge import iterators


class IteratorTestCases(TestCase):
    def test_iter_chunks(self):
        tests = [
            (range(13), 5, [(0, 1, 2, 3, 4), (5, 6, 7, 8, 9), (10, 11, 12)]),
            (range(10), 5, [(0, 1, 2, 3, 4), (5, 6, 7, 8, 9)]),
            (range(3), 5, [(0, 1, 2)]),
            (range(3), 1, [(0,), (1,), (2,)]),
            (range(0), 5, []),
        ]
        for input_data, chunk_size, expected in tests:
            with self.subTest(input_data=input_data, chunk_size=chunk_size):
                result = list(iterators.iter_chunks(input_data, chunk_size))
                self.assertEqual(expected, result)

    def test_iter_chunks_with_generator(self):
        result = list(iterators.iter_chunks((i for i in range(13)), 5))
        self.assertEqual([5, 5, 3], [len(chunk) for chunk in result])

    def test_iter_chunks_with_invalid_chunk_size(self):
        for chunk_size in (0, -1):
            with self.subTest(chunk_size=chunk_size):
                with self.assertRaises(ValueError):
                    list(iterators.iter_chunks(range(3), chunk_size))

    def test_iter_pairwise(self):
        tests = {
            (1,): [(1, None)],
            (1, 2): [(1, 2)],
            (1, 2, 3): [(1, 2), (2, 3)],
        }
        for input_data, expected in tests.items():
            with self.subTest(input_data=input_data):
                result = list(iterators.iter_pairwise(input_data))
                self.assertEqual(expected, result)
