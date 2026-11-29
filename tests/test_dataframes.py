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
