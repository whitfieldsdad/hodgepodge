from unittest import TestCase
from hodgepodge import dataframes

import polars as pl
import tempfile


class TestDataFrames(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.df = pl.DataFrame({
            "fruit": ["apple", "banana", "blueberry"],
            "colour": ["red", "yellow", "blue"],
            "quantity": [10, 7, 5]
        })

    def test_read_write_dataframe_with_csv_file(self):
        with tempfile.NamedTemporaryFile(mode='w+', suffix='.csv') as file:
            dataframes.write_dataframe(self.df, file.name)
            file.flush()
            
            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.shape, (3, 3))
            self.assertEqual(set(df.columns), {'fruit', 'colour', 'quantity'})

    def test_read_write_dataframe_with_json_file(self):
        with tempfile.NamedTemporaryFile(mode='w+', suffix='.json') as file:
            dataframes.write_dataframe(self.df, file.name)
            file.flush()
            
            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.shape, (3, 3))
            self.assertEqual(set(df.columns), {'fruit', 'colour', 'quantity'})

    def test_read_write_dataframe_with_jsonl_file(self):
        with tempfile.NamedTemporaryFile(mode='w+', suffix='.jsonl') as file:
            dataframes.write_dataframe(self.df, file.name)
            file.flush()
            
            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.shape, (3, 3))
            self.assertEqual(set(df.columns), {'fruit', 'colour', 'quantity'})

    def test_read_write_dataframe_with_parquet_file(self):
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            dataframes.write_dataframe(self.df, file.name)
            file.flush()
            
            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.shape, (3, 3))
            self.assertEqual(set(df.columns), {'fruit', 'colour', 'quantity'})

    def test_read_write_dataframe_with_yaml_file(self):
        with tempfile.NamedTemporaryFile(mode='w+', suffix='.yaml') as file:
            dataframes.write_dataframe(self.df, file.name)
            file.flush()
            
            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.shape, (3, 3))
            self.assertEqual(set(df.columns), {'fruit', 'colour', 'quantity'})

    def test_read_parquet_file_with_uuid_columns(self):
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        a = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        b = uuid.UUID('af854a3a-2127-422b-91ae-364da2000000')
        # pyarrow can't build nested extension arrays from Python objects, so build them from their storage
        def uuids(values):
            storage = pa.array([v.bytes if v else None for v in values], pa.binary(16))
            return pa.ExtensionArray.from_storage(pa.uuid(), storage)

        org = pa.StructArray.from_arrays(
            [uuids([b, None]), pa.array(['CVE', None])],
            names=['orgId', 'shortName'],
            mask=pa.array([False, True]),
        )
        orgs = pa.ListArray.from_arrays(
            pa.array([0, 1, 1], pa.int32()),
            pa.StructArray.from_arrays([uuids([a]), pa.array(['CISA-ADP'])], names=['orgId', 'shortName']),
        )
        table = pa.table({
            'id': uuids([a, None]),
            'name': ['CISA-ADP', 'CVE'],
            'org': org,
            'orgs': orgs,
        })
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            pq.write_table(table, file.name)

            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.schema['id'], pl.String)
            self.assertEqual(df.to_dicts(), [
                {'id': str(a), 'name': 'CISA-ADP', 'org': {'orgId': str(b), 'shortName': 'CVE'}, 'orgs': [{'orgId': str(a), 'shortName': 'CISA-ADP'}]},
                {'id': None, 'name': 'CVE', 'org': None, 'orgs': []},
            ])

    def test_read_parquet_file_with_json_columns(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        def json_values(values):
            return pa.ExtensionArray.from_storage(pa.json_(), pa.array(values, pa.string()))

        source = pa.StructArray.from_arrays(
            [json_values(['{"id": 1}', None]), pa.array(['INTERNAL', None])],
            names=['defect', 'discovery'],
            mask=pa.array([False, True]),
        )
        table = pa.table({
            'x_generator': json_values(['{"engine": "Vulnogram 0.1.0-dev"}', '"cveClient/1.0.15"']),
            'source': source,
            'todo': pa.ListArray.from_arrays(pa.array([0, 2, 2], pa.int32()), json_values(['[]', '{"a": null}'])),
        })
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            pq.write_table(table, file.name)
            self.assertIn('(JSON)', str(pq.ParquetFile(file.name).schema))

            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.schema['x_generator'], pl.String)
            self.assertEqual(df.to_dicts(), [
                {'x_generator': '{"engine": "Vulnogram 0.1.0-dev"}', 'source': {'defect': '{"id": 1}', 'discovery': 'INTERNAL'}, 'todo': ['[]', '{"a": null}']},
                {'x_generator': '"cveClient/1.0.15"', 'source': None, 'todo': []},
            ])

    def test_read_parquet_file_with_date_columns(self):
        import datetime
        import pyarrow as pa
        import pyarrow.parquet as pq

        a = datetime.date(2026, 1, 1)
        b = datetime.date(2026, 7, 31)
        table = pa.table({
            'published': pa.array([a, None], pa.date32()),
            'updated': pa.array([a, b], pa.date64()),
            'meta': pa.array([{'reserved': b}, None], pa.struct([('reserved', pa.date32())])),
            'history': pa.array([[a, b], []], pa.list_(pa.date32())),
        })
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            pq.write_table(table, file.name)

            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.schema['published'], pl.String)
            self.assertEqual(df.to_dicts(), [
                {'published': '2026-01-01', 'updated': '2026-01-01', 'meta': {'reserved': '2026-07-31'}, 'history': ['2026-01-01', '2026-07-31']},
                {'published': None, 'updated': '2026-07-31', 'meta': None, 'history': []},
            ])

    def test_read_parquet_file_with_timestamp_and_time_columns(self):
        import datetime
        import pyarrow as pa
        import pyarrow.parquet as pq

        a = datetime.datetime(2019, 1, 1, 6, 0)
        b = datetime.datetime(2019, 7, 31, 12, 30, 15, 123456)
        table = pa.table({
            'first_seen': pa.array([a, None], pa.timestamp('us')),
            'last_seen': pa.array([a, b], pa.timestamp('us', tz='UTC')),
            'start': pa.array([datetime.time(6, 0), datetime.time(23, 59, 59, 500000)], pa.time64('us')),
            'meta': pa.array([{'created': b}, None], pa.struct([('created', pa.timestamp('ms'))])),
            'history': pa.array([[a, b], []], pa.list_(pa.timestamp('ns'))),
        })
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            pq.write_table(table, file.name)

            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.schema['first_seen'], pl.String)
            self.assertEqual(df.to_dicts(), [
                {
                    'first_seen': '2019-01-01T06:00:00',
                    'last_seen': '2019-01-01T06:00:00+00:00',
                    'start': '06:00:00',
                    'meta': {'created': '2019-07-31T12:30:15.123'},
                    'history': ['2019-01-01T06:00:00', '2019-07-31T12:30:15.123456'],
                },
                {
                    'first_seen': None,
                    'last_seen': '2019-07-31T12:30:15.123456+00:00',
                    'start': '23:59:59.500',
                    'meta': None,
                    'history': [],
                },
            ])

    def test_read_parquet_file_with_map_columns(self):
        import datetime
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        # A map of JSON values (a null map, then an empty map), and a map with UUID keys and timestamp values
        json_values = pa.ExtensionArray.from_storage(pa.json_(pa.string()), pa.array(['"eng"', '{"x": 1}']))
        content = pa.MapArray.from_arrays(
            pa.array([0, 2, 2, 2]), pa.array(['lang', 'meta']), json_values, mask=pa.array([False, True, False]),
        )
        u = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        uuid_keys = pa.ExtensionArray.from_storage(pa.uuid(), pa.array([u.bytes], pa.binary(16)))
        seen = pa.MapArray.from_arrays(
            pa.array([0, 1, 1, 1]), uuid_keys, pa.array([datetime.datetime(2019, 1, 1, 6)], pa.timestamp('us')),
        )
        table = pa.table({'content': content, 'seen': seen})
        with tempfile.NamedTemporaryFile(mode='w+b', suffix='.parquet') as file:
            pq.write_table(table, file.name)

            df = dataframes.read_dataframe(file.name)
            self.assertEqual(df.schema['content'], pl.Map(pl.String, pl.String))
            self.assertEqual(df.to_dicts(), [
                {'content': {'lang': '"eng"', 'meta': '{"x": 1}'}, 'seen': {str(u): '2019-01-01T06:00:00'}},
                {'content': None, 'seen': {}},
                {'content': {}, 'seen': {}},
            ])


def _uuids(values):
    """
    Build an Arrow array of UUIDs (pyarrow can't build nested extension arrays from Python objects).
    """
    import pyarrow as pa
    storage = pa.array([v.bytes if v else None for v in values], pa.binary(16))
    return pa.ExtensionArray.from_storage(pa.uuid(), storage)


def _json_values(values):
    import pyarrow as pa
    return pa.ExtensionArray.from_storage(pa.json_(), pa.array(values, pa.string()))


class TestReadWriteDataFrameEdgeCases(TestCase):
    """
    Round trips through every supported file type, and edge cases found in real-world data.
    """
    FILE_EXTENSIONS = [
        '.csv', '.csv.gz', '.json', '.json.gz', '.jsonl', '.jsonl.gz', '.parquet',
        '.yaml', '.yaml.gz', '.yml', '.yml.gz',
    ]

    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.mkdtemp()

        # Nulls in every column, and non-ASCII text
        cls.flat = pl.DataFrame({
            'name': ['apple', 'crème brûlée', None, '🍌'],
            'quantity': [10, None, 3, 0],
            'price': [1.5, 2.0, None, -0.25],
            'ripe': [True, False, None, True],
        })
        cls.nested = pl.DataFrame({
            'id': [1, 2, 3],
            'tags': [['a', 'b'], [], None],
            'meta': [{'source': 'x', 'score': 1}, None, {'source': None, 'score': 2}],
            'history': [[{'step': 1}], [], [{'step': 2}, {'step': 3}]],
        })

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls.tempdir)

    def path(self, name: str) -> str:
        import os
        return os.path.join(self.tempdir, name)

    def test_round_trip_preserves_values(self):
        for ext in self.FILE_EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.path(f'flat{ext}')
                dataframes.write_dataframe(self.flat, path)
                df = dataframes.read_dataframe(path)
                self.assertEqual(df.select(self.flat.columns).to_dicts(), self.flat.to_dicts())

    def test_round_trip_preserves_nested_values(self):
        for ext in self.FILE_EXTENSIONS:
            if ext.startswith('.csv'):
                continue
            with self.subTest(ext=ext):
                path = self.path(f'nested{ext}')
                dataframes.write_dataframe(self.nested, path)
                df = dataframes.read_dataframe(path)
                self.assertEqual(df.select(self.nested.columns).to_dicts(), self.nested.to_dicts())

    def test_write_csv_with_nested_data_raises(self):
        for ext in ['.csv', '.csv.gz']:
            with self.subTest(ext=ext):
                with self.assertRaises(pl.exceptions.ComputeError):
                    dataframes.write_dataframe(self.nested, self.path(f'nested{ext}'))

    def test_gz_files_are_gzip_compressed(self):
        for ext in self.FILE_EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.path(f'compressed{ext}')
                dataframes.write_dataframe(self.flat, path)
                with open(path, 'rb') as f:
                    is_gzipped = f.read(2) == b'\x1f\x8b'
                self.assertEqual(is_gzipped, ext.endswith('.gz'))

    def test_read_gzipped_yaml_file(self):
        import gzip
        import yaml

        rows = [{'name': 'apple', 'tags': ['red']}, {'name': 'banana', 'tags': []}]
        for ext in ['.yaml.gz', '.yml.gz']:
            with self.subTest(ext=ext):
                path = self.path(f'external{ext}')
                with gzip.open(path, 'wt', encoding='utf-8') as f:
                    yaml.dump(rows, f)
                self.assertEqual(dataframes.read_dataframe(path).to_dicts(), rows)

    def test_rows_from_every_file_type_are_json_serializable(self):
        """
        Dates and timestamps are read as strings from every file type, so rows can be used to generate JSON schemas.
        """
        import datetime
        import json

        df = pl.DataFrame({
            'name': ['apple', None],
            'published': [datetime.date(2026, 1, 1), None],
            'first_seen': [datetime.datetime(2019, 1, 1, 6), None],
        })
        for ext in self.FILE_EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.path(f'dates{ext}')
                dataframes.write_dataframe(df, path)
                rows = dataframes.read_dataframe(path).to_dicts()
                self.assertEqual(json.loads(json.dumps(rows)), rows)
                self.assertEqual(rows[0]['published'], '2026-01-01')
                self.assertIsInstance(rows[0]['first_seen'], str)

    def test_read_yaml_file_with_dates_and_timestamps(self):
        """
        YAML parses unquoted dates and timestamps into `datetime` objects.
        """
        import gzip

        text = '- published: 2026-01-01\n  first_seen: 2019-01-01T06:00:00\n'
        for ext in ['.yaml', '.yaml.gz', '.yml', '.yml.gz']:
            with self.subTest(ext=ext):
                path = self.path(f'external-dates{ext}')
                opener = gzip.open if ext.endswith('.gz') else open
                with opener(path, 'wt', encoding='utf-8') as f:
                    f.write(text)
                self.assertEqual(
                    dataframes.read_dataframe(path).to_dicts(),
                    [{'published': '2026-01-01', 'first_seen': '2019-01-01T06:00:00'}],
                )

    def test_read_json_file_with_concatenated_documents_raises(self):
        """
        Pretty-printed documents written one after another aren't valid JSON or JSONL.
        """
        import json

        path = self.path('concatenated.json')
        with open(path, 'w') as f:
            f.write('\n'.join(json.dumps(row, indent=4) for row in self.flat.to_dicts()))
        with self.assertRaises(pl.exceptions.ComputeError):
            dataframes.read_dataframe(path)

    def test_read_json_file_with_a_single_document(self):
        import json

        doc = {'type': 'bundle', 'objects': [{'id': 'campaign--1'}]}
        path = self.path('single-document.json')
        with open(path, 'w') as f:
            json.dump(doc, f, indent=4)
        self.assertEqual(dataframes.read_dataframe(path).to_dicts(), [doc])

    def test_round_trip_empty_dataframe(self):
        empty = self.flat.clear()
        for ext in ['.csv', '.parquet']:
            with self.subTest(ext=ext):
                path = self.path(f'empty{ext}')
                dataframes.write_dataframe(empty, path)
                df = dataframes.read_dataframe(path)
                self.assertEqual(df.shape, (0, 4))
                self.assertEqual(df.columns, empty.columns)

        # Parquet files also keep the column types
        self.assertEqual(dataframes.read_dataframe(self.path('empty.parquet')).schema, empty.schema)

    def test_read_with_explicit_file_type(self):
        import os

        for file_type, ext in [('csv', '.csv'), ('json', '.json'), ('jsonl', '.jsonl'), ('parquet', '.parquet'), ('yaml', '.yaml')]:
            with self.subTest(file_type=file_type):
                path = self.path(f'explicit{ext}')
                dataframes.write_dataframe(self.flat, path)
                renamed = self.path(f'explicit-{file_type}.data')
                os.replace(path, renamed)

                df = dataframes.read_dataframe(renamed, file_type=file_type)
                self.assertEqual(df.select(self.flat.columns).to_dicts(), self.flat.to_dicts())

    def test_write_with_explicit_file_and_compression_type(self):
        import gzip
        import json
        import pyarrow.parquet as pq
        import yaml

        path = self.path('explicit-csv.data')
        dataframes.write_dataframe(self.flat, path, file_type='csv')
        with open(path) as f:
            self.assertEqual(f.readline().strip(), 'name,quantity,price,ripe')

        path = self.path('explicit-json-gzip.data')
        dataframes.write_dataframe(self.flat, path, file_type='json', compression_type='gzip')
        with gzip.open(path, 'rt') as f:
            self.assertEqual(json.load(f), self.flat.to_dicts())

        path = self.path('explicit-yaml-gzip.data')
        dataframes.write_dataframe(self.flat, path, file_type='yaml', compression_type='gzip')
        with gzip.open(path, 'rt') as f:
            self.assertEqual(yaml.safe_load(f), self.flat.to_dicts())

        path = self.path('explicit-zstd.parquet')
        dataframes.write_dataframe(self.flat, path, file_type='parquet', compression_type='zstd')
        self.assertEqual(pq.ParquetFile(path).metadata.row_group(0).column(0).compression, 'ZSTD')
        self.assertEqual(dataframes.read_dataframe(path).to_dicts(), self.flat.to_dicts())

    def test_unknown_file_extension_raises(self):
        for name in ['data.txt', 'data', 'data.json.bz2']:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    dataframes.read_dataframe(self.path(name))
                with self.assertRaises(ValueError):
                    dataframes.write_dataframe(self.flat, self.path(name))

    def test_unsupported_file_and_compression_type_raises(self):
        for file_type in ['csv', 'json', 'jsonl', 'yaml', 'xml']:
            with self.subTest(file_type=file_type):
                with self.assertRaises(ValueError):
                    dataframes.write_dataframe(self.flat, self.path('unsupported.data'), file_type=file_type, compression_type='bzip2')

    def test_read_unsupported_file_type_raises(self):
        with self.assertRaises(ValueError):
            dataframes.read_dataframe(self.path('flat.csv'), file_type='xml')

    def test_write_dates_and_timestamps_to_gzipped_json(self):
        import datetime
        import gzip
        import json

        df = pl.DataFrame({'day': [datetime.date(2026, 1, 1)], 'seen': [datetime.datetime(2019, 1, 1, 6, 0)]})
        path = self.path('dates.json.gz')
        dataframes.write_dataframe(df, path)
        with gzip.open(path, 'rt') as f:
            self.assertEqual(json.load(f), [{'day': '2026-01-01', 'seen': '2019-01-01T06:00:00'}])

    def test_read_parquet_file_without_logical_types_is_unchanged(self):
        path = self.path('plain.parquet')
        dataframes.write_dataframe(self.nested, path)
        df = dataframes.read_dataframe(path)
        self.assertEqual(df.schema, self.nested.schema)
        self.assertEqual(df.to_dicts(), self.nested.to_dicts())

    def test_read_parquet_file_preserves_column_order(self):
        import datetime
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        table = pa.table({
            'z': [1],
            'id': _uuids([uuid.uuid4()]),
            'a': ['x'],
            'seen': pa.array([datetime.datetime(2019, 1, 1)], pa.timestamp('us')),
        })
        path = self.path('order.parquet')
        pq.write_table(table, path)
        self.assertEqual(dataframes.read_dataframe(path).columns, ['z', 'id', 'a', 'seen'])

    def test_read_parquet_file_with_timestamp_units_and_time_zones(self):
        import datetime
        import pyarrow as pa
        import pyarrow.parquet as pq

        value = datetime.datetime(2019, 1, 1, 6, 0, 0, 123000)
        table = pa.table({
            'ms': pa.array([value, None], pa.timestamp('ms')),
            'us': pa.array([value, None], pa.timestamp('us')),
            'ns': pa.array([value, None], pa.timestamp('ns')),
            'toronto': pa.array([datetime.datetime(2019, 1, 1, 11, 0), None], pa.timestamp('us', tz='America/Toronto')),
            'date64': pa.array([datetime.date(2026, 7, 31), None], pa.date64()),
            'time32': pa.array([datetime.time(6, 0, 1, 500000), None], pa.time32('ms')),
            'time64': pa.array([datetime.time(23, 59, 59), None], pa.time64('ns')),
        })
        path = self.path('timestamps.parquet')
        pq.write_table(table, path)

        df = dataframes.read_dataframe(path)
        self.assertTrue(all(dtype == pl.String for dtype in df.schema.values()))
        self.assertEqual(df.to_dicts(), [
            {
                'ms': '2019-01-01T06:00:00.123',
                'us': '2019-01-01T06:00:00.123',
                'ns': '2019-01-01T06:00:00.123',
                'toronto': '2019-01-01T06:00:00-05:00',
                'date64': '2026-07-31',
                'time32': '06:00:01.500',
                'time64': '23:59:59',
            },
            dict.fromkeys(['ms', 'us', 'ns', 'toronto', 'date64', 'time32', 'time64']),
        ])

    def test_read_parquet_file_with_large_and_fixed_size_lists(self):
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        a = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        b = uuid.UUID('af854a3a-2127-422b-91ae-364da2000000')
        table = pa.table({
            'large': pa.LargeListArray.from_arrays(pa.array([0, 2, 2], pa.int64()), _uuids([a, b])),
            'fixed': pa.FixedSizeListArray.from_arrays(_uuids([a, b, b, a]), 2),
        })
        # Polars reads fixed-size lists as `Array` when the file includes Arrow schema metadata, and as `List` otherwise
        for store_schema in [True, False]:
            with self.subTest(store_schema=store_schema):
                path = self.path(f'lists-{store_schema}.parquet')
                pq.write_table(table, path, store_schema=store_schema)
                self.assertEqual(dataframes.read_dataframe(path).to_dicts(), [
                    {'large': [str(a), str(b)], 'fixed': [str(a), str(b)]},
                    {'large': [], 'fixed': [str(b), str(a)]},
                ])

    def test_read_parquet_file_without_arrow_schema_metadata(self):
        """
        Files written by DuckDB don't include Arrow schema metadata, so Polars reads UUID and JSON values as `Binary`.
        """
        import datetime
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        u = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        content = pa.MapArray.from_arrays(pa.array([0, 1, 1]), pa.array(['lang']), _json_values(['"eng"']))
        table = pa.table({
            'id': _uuids([u, None]),
            'x_generator': _json_values(['{"engine": "Vulnogram"}', None]),
            'content': content,
            'published': pa.array([datetime.datetime(2019, 1, 1, 6), None], pa.timestamp('us', tz='UTC')),
        })
        path = self.path('duckdb.parquet')
        pq.write_table(table, path, store_schema=False)

        raw = pl.read_parquet(path)
        self.assertEqual(raw.schema['id'], pl.Binary)
        self.assertEqual(raw.schema['content'], pl.Map(pl.String, pl.Binary))

        df = dataframes.read_dataframe(path)
        self.assertEqual(df.to_dicts(), [
            {'id': str(u), 'x_generator': '{"engine": "Vulnogram"}', 'content': {'lang': '"eng"'}, 'published': '2019-01-01T06:00:00+00:00'},
            {'id': None, 'x_generator': None, 'content': {}, 'published': None},
        ])

    def test_read_parquet_file_with_deeply_nested_logical_types(self):
        """
        Values that need converting inside lists of structs of maps of lists, etc.
        """
        import datetime
        import uuid
        import pyarrow as pa
        import pyarrow.parquet as pq

        u = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        seen = datetime.datetime(2019, 1, 1, 6)

        # list<struct<id: uuid, events: map<string, list<timestamp>>>>
        events = pa.MapArray.from_arrays(
            pa.array([0, 1, 1]),
            pa.array(['seen']),
            pa.ListArray.from_arrays(pa.array([0, 2], pa.int32()), pa.array([seen, None], pa.timestamp('us'))),
        )
        items = pa.StructArray.from_arrays([_uuids([u, None]), events], names=['id', 'events'])
        table = pa.table({'items': pa.ListArray.from_arrays(pa.array([0, 2, 2], pa.int32()), items)})
        path = self.path('deep.parquet')
        pq.write_table(table, path)

        self.assertEqual(dataframes.read_dataframe(path).to_dicts(), [
            {'items': [
                {'id': str(u), 'events': {'seen': ['2019-01-01T06:00:00', None]}},
                {'id': None, 'events': {}},
            ]},
            {'items': []},
        ])

    def test_read_parquet_file_with_null_map_values(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        content = pa.MapArray.from_arrays(pa.array([0, 2]), pa.array(['a', 'b']), _json_values(['1', None]))
        path = self.path('null-map-values.parquet')
        pq.write_table(pa.table({'content': content}), path)
        self.assertEqual(dataframes.read_dataframe(path).to_dicts(), [{'content': {'a': '1', 'b': None}}])

    def test_read_jsonl_file_with_fields_that_change_type(self):
        """
        Polars converts fields that change type to strings (use `files.read_documents_from_file` to keep their types).
        """
        import json

        path = self.path('mixed.jsonl')
        with open(path, 'w') as f:
            for row in [{'g': None}] * 150 + [{'g': 'x'}, {'g': {'k': 'v'}}]:
                f.write(json.dumps(row) + '\n')

        df = dataframes.read_dataframe(path)
        self.assertEqual(df.schema, {'g': pl.String})
        self.assertEqual(df['g'].to_list(), [None] * 150 + ['x', '{"k": "v"}'])
