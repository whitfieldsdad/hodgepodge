from unittest import TestCase, mock
from hodgepodge import files, dataframes

import gzip
import json
import polars as pl
import shutil
import tempfile
import os


class TestFiles(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.mkdtemp()

        cls.file_a_path = os.path.join(cls.tempdir, 'a.txt')
        with open(cls.file_a_path, 'w') as f:
            f.write("Hello, World!")
        
        cls.subdir_path = os.path.join(cls.tempdir, 'subdir')
        os.makedirs(cls.subdir_path, exist_ok=True)
    
        cls.file_b_path = os.path.join(cls.subdir_path, 'b.txt')
        with open(cls.file_b_path, 'w') as f:
            f.write("Goodbye, World!")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tempdir)

    def test_iter_file_paths(self):
        expected = [
            self.file_a_path,
            self.file_b_path,
        ]
        result = list(files.iter_file_paths(self.tempdir, include_files=True, include_directories=False))
        self.assertEqual(set(expected), set(result))

    def test_iter_file_paths_with_globs(self):
        with tempfile.TemporaryDirectory() as root:
            root = os.path.realpath(root)
            names = ['v-1/a.json', 'v-1/nested/b.json', 'v-2/a.json', 'other/c.json', 'd[1].json', 'd1.json']
            for name in names:
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, 'w').close()

            examples = [
                (['v-*'], ['v-1/a.json', 'v-1/nested/b.json', 'v-2/a.json']),
                (['v-*', 'v-1', 'v-1/a.json'], ['v-1/a.json', 'v-1/nested/b.json', 'v-2/a.json']),
                (['v-*/*.json'], ['v-1/a.json', 'v-2/a.json']),
                (['v-1/**/*.json'], ['v-1/a.json', 'v-1/nested/b.json']),
                (['d[1].json'], ['d[1].json']),
                (['d[0-9].json'], ['d1.json']),
                (['missing-*'], []),
            ]
            with mock.patch.dict(os.environ, {'HOME': root}):
                for patterns, expected in examples:
                    for prefix in (root, '~', '$HOME'):
                        with self.subTest(patterns=patterns, prefix=prefix):
                            result = list(files.iter_file_paths([f'{prefix}/{p}' for p in patterns]))
                            self.assertEqual(sorted(os.path.join(root, e) for e in expected), sorted(result))

    def test_iter_file_paths_matches_patterns_against_filenames(self):
        with tempfile.TemporaryDirectory() as root:
            root = os.path.realpath(root)
            for name in ['stix2-data/stix2-a.json', 'stix2-data/b.json']:
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, 'w').close()

            a, b = (os.path.join(root, 'stix2-data', name) for name in ('stix2-a.json', 'b.json'))
            self.assertEqual([a], list(files.iter_file_paths(root, filename_patterns=['stix2-*'])))
            self.assertEqual([b], list(files.iter_file_paths(root, excluded_filename_patterns=['stix2-*'])))
            self.assertEqual([], list(files.iter_file_paths(root, filename_patterns=['*stix2-data*'])))

    def test_get_file_metadata(self):
        result = files.get_file_metadata(
            self.file_a_path, 
            include_size=True, 
            include_hashes=True,
        )
        self.assertEqual(result.path, self.file_a_path)
        self.assertEqual(result.name, 'a.txt')
        self.assertIsNotNone(result.size)
        self.assertIsNotNone(result.hashes)

    def test_get_non_overlapping_paths(self):
        examples = {
            ('/var', '/var/log'): ['/var'],
            ('/var/log', '/var/log/data-source/log.txt'): ['/var/log'],
            ('/etc', '/var/log'): ['/etc', '/var/log'],
        }
        for (a, b), expected in examples.items():
            with self.subTest(a=a, b=b):
                result = files.get_non_overlapping_paths([a, b])
                self.assertEqual(set(expected), set(result))

    def test_path_overlaps(self):
        examples = {
            ('/var', '/var/log'): True,
            ('/var/log', '/var/log/data-source/log.txt'): True,
            ('/etc', '/var/log'): False,
        }
        for (a, b), expected in examples.items():
            with self.subTest(a=a, b=b):
                result = files.path_overlaps(a, b)
                self.assertEqual(result, expected)

    def test_get_real_path_expands_tilde(self):
        home = '~'
        expected = os.path.expanduser(home)
        result = files.get_real_path(home)
        self.assertEqual(result, expected)

    def test_read_documents_from_file_with_mixed_types(self):
        # The same field holds different types in different documents, so these can't be read into a dataframe
        rows = [{'id': i, 'generator': None} for i in range(200)] + [
            {'id': 200, 'generator': 'vulnogram'},
            {'id': 201, 'generator': ['a', 'b']},
            {'id': 202, 'generator': {'engine': 'Vulnogram 0.1.0-dev'}},
        ]
        for suffix in ['.json', '.json.gz', '.jsonl', '.jsonl.gz']:
            with self.subTest(suffix=suffix):
                path = os.path.join(self.tempdir, f'mixed{suffix}')
                opener = gzip.open if suffix.endswith('.gz') else open
                with opener(path, 'wt', encoding='utf-8') as f:
                    if '.jsonl' in suffix:
                        f.write('\n'.join(json.dumps(row) for row in rows) + '\n')
                    else:
                        json.dump(rows, f)
                result = list(files.read_documents_from_file(path))
                self.assertEqual(rows, result)

    def test_read_documents_from_file(self):
        rows = [
            {'name': 'Alice', 'age': 30},
            {'name': 'Bob', 'age': 25},
        ]
        for suffix in ['.csv', '.csv.gz', '.json', '.json.gz', '.jsonl', '.jsonl.gz', '.parquet', '.yaml']:
            with self.subTest(suffix=suffix):
                with tempfile.NamedTemporaryFile(mode='w+', suffix=suffix, delete=True) as temp_file:
                    dataframes.write_dataframe(pl.DataFrame(rows), temp_file.name)
                    try:
                        result = list(files.read_documents_from_file(temp_file.name))
                        self.assertEqual(rows, result)
                    finally:
                        os.remove(temp_file.name)


class TestReplaceFileWhenComplete(TestCase):
    def test_file_is_only_replaced_on_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'a.png')
            with files.replace_file_when_complete(path) as temp_path:
                self.assertTrue(temp_path.endswith('.png'))
                with open(temp_path, 'w') as f:
                    f.write('complete')
                self.assertFalse(os.path.exists(path))

            with self.assertRaises(ValueError):
                with files.replace_file_when_complete(path) as temp_path:
                    with open(temp_path, 'w') as f:
                        f.write('partial')
                    raise ValueError()

            with open(path) as f:
                self.assertEqual('complete', f.read())
            self.assertEqual(['a.png'], os.listdir(directory))
