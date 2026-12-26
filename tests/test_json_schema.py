import datetime
import gzip
import json
import os
import shutil
import tempfile
import uuid
from unittest import TestCase, mock, skipUnless

from click.testing import CliRunner
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import subprocess
import sys
import yaml

from hodgepodge import dataframes, json_schema

SCHEMA_URI = 'http://json-schema.org/schema#'

FILE_EXTENSIONS = [
    '.json', '.json.gz',
    '.jsonl', '.jsonl.gz',
    '.csv', '.csv.gz',
    '.parquet',
    '.yaml', '.yaml.gz', '.yml', '.yml.gz',
]

# Documents with nested objects, arrays of objects, a field that changes type, and nullable fields
DOCS = [
    {
        'id': 1,
        'tags': ['a'],
        'user': {'name': 'alice', 'roles': [{'id': 1, 'scope': 'admin'}]},
        'credit': 'bob',
        'affected': None,
        'meta': None,
    },
    {
        'id': 2,
        'tags': [],
        'user': {'name': 'carol', 'roles': []},
        'credit': {'name': 'dave'},
        'affected': [{'product': 'x'}],
        'meta': {'source': 'nvd'},
    },
]
DOCS_KEYS = [
    'affected[]',
    'affected[].product',
    'credit',
    'credit.name',
    'id',
    'meta',
    'meta.source',
    'tags[]',
    'user',
    'user.name',
    'user.roles[]',
    'user.roles[].id',
    'user.roles[].scope',
]


class TestJsonSchema(TestCase):
    def test_get_json_schema_from_dicts(self):
        hosts = [
            {'ip_address': '192.168.1.1', 'hostname': 'a'},
            {'ip_address': '192.168.1.2', 'hostname': 'b'},
            {'ip_address': '192.168.1.3', 'hostname': 'c'},
        ]
        expected = {
            "$schema": "http://json-schema.org/schema#",
            "type": "object",
            "properties": {
                "ip_address": {
                    "type": "string"
                },
                "hostname": {
                    "type": "string"
                }
            },
            "required": [
                "hostname",
                "ip_address"
            ]
        }
        result = json_schema.get_json_schema_from_objects(hosts)
        self.assertEqual(result, expected)


class TestGetJsonSchemaFromDicts(TestCase):
    def test_optional_properties_are_not_required(self):
        schema = json_schema.get_json_schema_from_objects([{'a': 1, 'b': 'x'}, {'a': 2}])
        self.assertEqual(schema['required'], ['a'])
        self.assertEqual(schema['properties']['b'], {'type': 'string'})

    def test_properties_that_change_type(self):
        schema = json_schema.get_json_schema_from_objects(DOCS)
        self.assertEqual(schema['properties']['credit'], {
            'anyOf': [
                {'type': 'string'},
                {'type': 'object', 'properties': {'name': {'type': 'string'}}, 'required': ['name']},
            ],
        })

    def test_scalar_properties_that_change_type(self):
        schema = json_schema.get_json_schema_from_objects([{'score': 1}, {'score': 1.5}, {'score': '1.5'}, {'score': None}])
        self.assertEqual(schema['properties']['score'], {'type': ['null', 'number', 'string']})

    def test_nullable_properties(self):
        schema = json_schema.get_json_schema_from_objects(DOCS)
        self.assertEqual(schema['properties']['meta'], {
            'anyOf': [
                {'type': 'null'},
                {'type': 'object', 'properties': {'source': {'type': 'string'}}, 'required': ['source']},
            ],
        })

    def test_nested_objects_and_arrays(self):
        schema = json_schema.get_json_schema_from_objects(DOCS)
        self.assertEqual(schema['properties']['tags'], {'type': 'array', 'items': {'type': 'string'}})
        self.assertEqual(schema['properties']['user'], {
            'type': 'object',
            'properties': {
                'name': {'type': 'string'},
                'roles': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {'id': {'type': 'integer'}, 'scope': {'type': 'string'}},
                        'required': ['id', 'scope'],
                    },
                },
            },
            'required': ['name', 'roles'],
        })

    def test_no_documents(self):
        self.assertEqual(json_schema.get_json_schema_from_objects([]), {'$schema': SCHEMA_URI})

    def test_documents_from_a_generator(self):
        schema = json_schema.get_json_schema_from_objects(doc for doc in DOCS)
        self.assertEqual(schema, json_schema.get_json_schema_from_objects(DOCS))

    def test_dates_and_timestamps_raise(self):
        """
        Only JSON types are supported, which is why `dataframes.read_dataframe` converts dates and timestamps to strings.
        """
        for value in [datetime.date(2026, 1, 1), datetime.datetime(2019, 1, 1, 6), b'"eng"']:
            with self.subTest(value=value):
                with self.assertRaises(Exception):
                    json_schema.get_json_schema_from_objects([{'a': value}])

    def test_get_json_schema_from_dict(self):
        self.assertEqual(
            json_schema.get_json_schema(DOCS[0]),
            json_schema.get_json_schema_from_objects(DOCS[:1]),
        )


class TestIgnoredProperties(TestCase):
    def get_keys(self, ignored_properties):
        schema = json_schema.get_json_schema_from_objects(DOCS, ignored_properties=ignored_properties)
        return list(json_schema.get_keys_from_json_schema(schema))

    def test_no_ignored_properties(self):
        self.assertEqual(self.get_keys([]), DOCS_KEYS)
        self.assertEqual(self.get_keys(None), DOCS_KEYS)

    def test_top_level_property(self):
        self.assertEqual(self.get_keys(['id']), [k for k in DOCS_KEYS if k != 'id'])

    def test_nested_property(self):
        self.assertEqual(self.get_keys(['user.name']), [k for k in DOCS_KEYS if k != 'user.name'])

    def test_property_of_array_items(self):
        self.assertEqual(self.get_keys(['user.roles[].scope']), [k for k in DOCS_KEYS if k != 'user.roles[].scope'])

    def test_array_property_with_or_without_brackets(self):
        for ignored in ['tags[]', 'tags']:
            with self.subTest(ignored=ignored):
                self.assertEqual(self.get_keys([ignored]), [k for k in DOCS_KEYS if k != 'tags[]'])

    def test_property_with_children_drops_children(self):
        expected = [k for k in DOCS_KEYS if not k.startswith('user')]
        self.assertEqual(self.get_keys(['user']), expected)
        self.assertEqual(self.get_keys(['user', 'user.name', 'user.roles[].id']), expected)

    def test_properties_under_any_of(self):
        self.assertEqual(self.get_keys(['credit.name']), [k for k in DOCS_KEYS if k != 'credit.name'])
        self.assertEqual(self.get_keys(['meta.source']), [k for k in DOCS_KEYS if k != 'meta.source'])
        self.assertEqual(self.get_keys(['affected[].product']), [k for k in DOCS_KEYS if k != 'affected[].product'])

    def test_missing_property_is_ignored(self):
        self.assertEqual(self.get_keys(['missing', 'user.missing', 'tags[].missing']), DOCS_KEYS)

    def test_dropped_properties_are_not_required(self):
        schema = json_schema.get_json_schema_from_objects(DOCS, ignored_properties=['id', 'user.name'])
        self.assertNotIn('id', schema['required'])
        self.assertEqual(schema['properties']['user']['required'], ['roles'])

        schema = json_schema.get_json_schema_from_objects([{'a': 1}], ignored_properties=['a'])
        self.assertNotIn('required', schema)


class TestGetKeysFromJsonSchema(TestCase):
    def test_keys(self):
        schema = json_schema.get_json_schema_from_objects(DOCS)
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), DOCS_KEYS)

    def test_keys_are_sorted_and_unique(self):
        schema = json_schema.get_json_schema_from_objects(DOCS * 3)
        keys = list(json_schema.get_keys_from_json_schema(schema))
        self.assertEqual(keys, sorted(set(keys)))

    def test_property_that_is_an_array_or_another_type(self):
        schema = json_schema.get_json_schema_from_objects([{'credit': 'x'}, {'credit': [{'name': 'y'}]}])
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['credit', 'credit[]', 'credit[].name'])

    def test_nullable_array(self):
        schema = json_schema.get_json_schema_from_objects([{'a': None}, {'a': [1]}])
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['a[]'])

    def test_property_that_is_always_null(self):
        schema = json_schema.get_json_schema_from_objects([{'a': None}])
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['a'])

    def test_array_items_that_change_type(self):
        schema = json_schema.get_json_schema_from_objects([{'l': [{'a': 1}, 'x']}])
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['l[]', 'l[].a'])

    def test_type_list(self):
        schema = {
            'type': 'object',
            'properties': {
                'o': {'type': ['object', 'null'], 'properties': {'p': {'type': 'string'}}},
                'l': {'type': ['array', 'null'], 'items': {'type': 'object', 'properties': {'q': {'type': 'integer'}}}},
            },
        }
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['l[]', 'l[].q', 'o', 'o.p'])

    def test_any_of_at_root(self):
        schema = {'anyOf': [{'type': 'object', 'properties': {'x': {'type': 'string'}}}, {'type': 'null'}]}
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['x'])

    def test_empty_object_and_array(self):
        schema = json_schema.get_json_schema_from_objects([{'o': {}, 'l': []}])
        self.assertEqual(list(json_schema.get_keys_from_json_schema(schema)), ['l[]', 'o'])

    def test_empty_schema(self):
        self.assertEqual(list(json_schema.get_keys_from_json_schema({'$schema': SCHEMA_URI})), [])


class TestMergeJsonSchemas(TestCase):
    def test_no_schemas_raises(self):
        with self.assertRaises(ValueError):
            json_schema.merge_json_schemas([])

    def test_one_schema(self):
        schema = json_schema.get_json_schema_from_objects(DOCS)
        self.assertIs(json_schema.merge_json_schemas([schema]), schema)

    def test_schemas_with_different_properties(self):
        a = json_schema.get_json_schema({'a': 1})
        b = json_schema.get_json_schema({'b': 'x'})
        self.assertEqual(json_schema.merge_json_schemas([a, b]), {
            '$schema': SCHEMA_URI,
            'type': 'object',
            'properties': {'a': {'type': 'integer'}, 'b': {'type': 'string'}},
        })

    def test_schemas_with_different_types(self):
        a = json_schema.get_json_schema({'a': 1})
        b = json_schema.get_json_schema({'a': 'x'})
        merged = json_schema.merge_json_schemas(iter([a, b]))
        self.assertEqual(merged['properties']['a'], {'type': ['integer', 'string']})
        self.assertEqual(merged['required'], ['a'])

    def test_merged_schema_matches_schema_of_all_documents(self):
        schemas = [json_schema.get_json_schema(doc) for doc in DOCS]
        self.assertEqual(
            list(json_schema.get_keys_from_json_schema(json_schema.merge_json_schemas(schemas))),
            list(json_schema.get_keys_from_json_schema(json_schema.get_json_schema_from_objects(DOCS))),
        )


class TestGetJsonSchemaFromFiles(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tempdir)

    def path(self, name: str) -> str:
        return os.path.join(self.tempdir, name)

    def write_json_documents(self, name: str, docs: list) -> str:
        path = self.path(name)
        opener = gzip.open if name.endswith('.gz') else open
        with opener(path, 'wt', encoding='utf-8') as f:
            if '.jsonl' in name:
                f.write(''.join(json.dumps(doc) + '\n' for doc in docs))
            else:
                json.dump(docs, f)
        return path

    def write_text(self, name: str, text: str) -> str:
        path = self.path(name)
        opener = gzip.open if name.endswith('.gz') else open
        with opener(path, 'wt', encoding='utf-8') as f:
            f.write(text)
        return path

    def test_every_file_type_has_the_same_schema(self):
        """
        Each file contains a list of documents, so the schema describes the documents (not the list, and not columns).
        """
        rows = [{'name': 'apple', 'quantity': 10, 'price': 1.5, 'ripe': True}, {'name': 'kiwi', 'quantity': 3, 'price': 0.5, 'ripe': False}]
        expected = json_schema.get_json_schema_from_objects(rows)
        self.assertEqual(expected['type'], 'object')

        df = pl.DataFrame(rows)
        for ext in FILE_EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.path(f'fruit{ext}')
                dataframes.write_dataframe(df, path)
                self.assertEqual(json_schema.get_json_schema_from_file(path), expected)
                self.assertEqual(json_schema.get_json_schema_from_files([path]), expected)
                self.assertEqual(json_schema.get_json_schema_from_files(path), expected)

    def test_every_file_type_with_nested_documents(self):
        """
        CSV files are excluded because they can't store nested values.
        """
        df = pl.DataFrame({
            'id': [1, 2],
            'tags': [['a'], []],
            'user': [{'name': 'alice', 'roles': [{'id': 1}]}, {'name': 'carol', 'roles': []}],
            'meta': [None, {'source': 'nvd'}],
        })
        expected = json_schema.get_json_schema_from_objects(df.to_dicts())
        for ext in FILE_EXTENSIONS:
            if ext.startswith('.csv'):
                continue
            with self.subTest(ext=ext):
                path = self.path(f'nested{ext}')
                dataframes.write_dataframe(df, path)
                schema = json_schema.get_json_schema_from_file(path)
                self.assertEqual(schema, expected)
                self.assertEqual(
                    list(json_schema.get_keys_from_json_schema(schema)),
                    ['id', 'meta', 'meta.source', 'tags[]', 'user', 'user.name', 'user.roles[]', 'user.roles[].id'],
                )

    def test_every_file_type_with_dates_and_timestamps(self):
        """
        Dates and timestamps become strings no matter which file type they're read from.
        """
        df = pl.DataFrame({'published': [datetime.date(2026, 1, 1)], 'first_seen': [datetime.datetime(2019, 1, 1, 6)]})
        for ext in FILE_EXTENSIONS:
            with self.subTest(ext=ext):
                path = self.path(f'dates{ext}')
                dataframes.write_dataframe(df, path)
                schema = json_schema.get_json_schema_from_file(path)
                self.assertEqual(schema['properties'], {'published': {'type': 'string'}, 'first_seen': {'type': 'string'}})

    def test_json_and_yaml_files_with_a_single_document(self):
        """
        e.g. a STIX 2 bundle, which is a single object rather than a list of objects.
        """
        doc = {'type': 'bundle', 'id': 'bundle--1', 'objects': [{'type': 'campaign', 'id': 'campaign--1'}]}
        expected = json_schema.get_json_schema(doc)
        for ext in ['.json', '.json.gz', '.yaml', '.yaml.gz', '.yml', '.yml.gz']:
            with self.subTest(ext=ext):
                text = yaml.safe_dump(doc) if '.y' in ext else json.dumps(doc, indent=4)
                path = self.write_text(f'single-document{ext}', text)
                self.assertEqual(json_schema.get_json_schema_from_file(path), expected)
                self.assertEqual(
                    list(json_schema.get_keys_from_json_schema(json_schema.get_json_schema_from_file(path))),
                    ['id', 'objects[]', 'objects[].id', 'objects[].type', 'type'],
                )

    def test_json_file_with_concatenated_documents_raises(self):
        """
        Pretty-printed documents written one after another aren't valid JSON or JSONL.
        """
        text = '\n'.join(json.dumps(doc, indent=4) for doc in DOCS)
        for ext in ['.json', '.json.gz']:
            with self.subTest(ext=ext):
                path = self.write_text(f'concatenated{ext}', text)
                with self.assertRaisesRegex(json.JSONDecodeError, 'Extra data'):
                    json_schema.get_json_schema_from_file(path)

    def test_jsonl_file_with_blank_lines(self):
        text = '\n' + '\n\n'.join(json.dumps(doc) for doc in DOCS) + '\n\n'
        for ext in ['.jsonl', '.jsonl.gz']:
            with self.subTest(ext=ext):
                path = self.write_text(f'blank-lines{ext}', text)
                self.assertEqual(json_schema.get_json_schema_from_file(path), json_schema.get_json_schema_from_objects(DOCS))

    def test_yaml_file_with_dates_and_timestamps(self):
        """
        YAML parses unquoted dates and timestamps into `datetime` objects, which aren't JSON types.
        """
        text = 'published: 2026-01-01\nfirst_seen: 2019-01-01T06:00:00\n'
        for ext in ['.yaml', '.yaml.gz', '.yml', '.yml.gz']:
            with self.subTest(ext=ext):
                path = self.write_text(f'dates{ext}', text)
                schema = json_schema.get_json_schema_from_file(path)
                self.assertEqual(schema['properties'], {'published': {'type': 'string'}, 'first_seen': {'type': 'string'}})

    def test_unsupported_file_type_raises(self):
        for ext in ['.txt', '.xml', '.json.zst', '.parquet.gz', '']:
            with self.subTest(ext=ext):
                path = self.write_text(f'unsupported{ext}', '{}')
                with self.assertRaisesRegex(ValueError, 'Unsupported file type'):
                    json_schema.get_json_schema_from_file(path)
                with self.assertRaisesRegex(ValueError, 'Unsupported file type'):
                    json_schema.get_json_schema_from_files([path])

    def test_no_files_raises(self):
        with self.assertRaises(ValueError):
            json_schema.get_json_schema_from_files([])

    def test_multiple_files_are_merged_in_order(self):
        """
        The first file is the slowest to read, so merging schemas in the order that reads finish would change the order
        of `anyOf` branches (genson lists scalar types first, then arrays and objects in the order they were added).
        """
        docs_by_file = [
            [{'generator': {'engine': 'Vulnogram'}}] * 20000,
            [{'generator': ['a']}],
            [{'generator': 'vulnogram'}],
        ]
        paths = [self.write_json_documents(f'ordered-{i}.jsonl', docs) for i, docs in enumerate(docs_by_file)]
        expected = json_schema.get_json_schema_from_objects(doc for docs in docs_by_file for doc in docs)
        for _ in range(3):
            self.assertEqual(json_schema.get_json_schema_from_files(paths, max_workers=len(paths)), expected)

    def test_every_file_type_together(self):
        rows = [{'name': 'apple', 'quantity': 10}]
        paths = []
        for ext in FILE_EXTENSIONS:
            path = self.path(f'together{ext}')
            dataframes.write_dataframe(pl.DataFrame(rows), path)
            paths.append(path)
        self.assertEqual(json_schema.get_json_schema_from_files(paths), json_schema.get_json_schema_from_objects(rows))
        self.assertEqual(json_schema.get_keys_from_files(paths), {'name', 'quantity'})

    def test_get_json_schema_from_file(self):
        path = self.write_json_documents('single.jsonl.gz', DOCS)
        self.assertEqual(json_schema.get_json_schema_from_file(path), json_schema.get_json_schema_from_objects(DOCS))

        schema = json_schema.get_json_schema_from_file(path, ignored_properties=['user'])
        self.assertNotIn('user', schema['properties'])

    def test_path_as_string(self):
        path = self.write_json_documents('string-path.jsonl', DOCS)
        self.assertEqual(json_schema.get_json_schema_from_files(path), json_schema.get_json_schema_from_objects(DOCS))

    def test_json_documents_with_properties_that_change_type(self):
        # The first 100+ documents have no value for `generator`, then it's a string, an array, and an object
        docs = [{'id': i, 'generator': None} for i in range(150)] + [
            {'id': 150, 'generator': 'vulnogram'},
            {'id': 151, 'generator': ['a']},
            {'id': 152, 'generator': {'engine': 'Vulnogram'}},
        ]
        for ext in ['.json', '.json.gz', '.jsonl', '.jsonl.gz']:
            with self.subTest(ext=ext):
                path = self.write_json_documents(f'mixed{ext}', docs)
                schema = json_schema.get_json_schema_from_files([path])
                self.assertEqual(schema, json_schema.get_json_schema_from_objects(docs))
                self.assertEqual(
                    list(json_schema.get_keys_from_json_schema(schema)),
                    ['generator', 'generator.engine', 'generator[]', 'id'],
                )

    def test_parquet_file_with_logical_types(self):
        """
        UUIDs, JSON values, dates, timestamps, and times (including ones in maps) become strings.
        """
        u = uuid.UUID('134c704f-9b21-4f2e-91b3-4a467353bcc0')
        content = pa.MapArray.from_arrays(
            pa.array([0, 1]), pa.array(['lang']), pa.ExtensionArray.from_storage(pa.json_(), pa.array(['"eng"'])),
        )
        table = pa.table({
            'id': pa.ExtensionArray.from_storage(pa.uuid(), pa.array([u.bytes], pa.binary(16))),
            'x_generator': pa.ExtensionArray.from_storage(pa.json_(), pa.array(['{"engine": "Vulnogram"}'])),
            'content': content,
            'published': pa.array([datetime.date(2026, 1, 1)], pa.date32()),
            'first_seen': pa.array([datetime.datetime(2019, 1, 1, 6)], pa.timestamp('us')),
            'start': pa.array([datetime.time(6, 0)], pa.time64('us')),
        })
        for store_schema in [True, False]:
            with self.subTest(store_schema=store_schema):
                path = self.path(f'logical-types-{store_schema}.parquet')
                pq.write_table(table, path, store_schema=store_schema)
                schema = json_schema.get_json_schema_from_files([path])
                self.assertEqual(schema['properties'], {
                    'id': {'type': 'string'},
                    'x_generator': {'type': 'string'},
                    'content': {'type': 'object', 'properties': {'lang': {'type': 'string'}}, 'required': ['lang']},
                    'published': {'type': 'string'},
                    'first_seen': {'type': 'string'},
                    'start': {'type': 'string'},
                })

    def test_multiple_files(self):
        a = self.write_json_documents('a.jsonl', DOCS[:1])
        b = self.write_json_documents('b.json', DOCS[1:])
        expected = json_schema.get_json_schema_from_objects(DOCS)
        self.assertEqual(json_schema.get_json_schema_from_files([a, b]), expected)

    def test_ignored_properties(self):
        path = self.write_json_documents('ignored.jsonl', DOCS)
        schema = json_schema.get_json_schema_from_files([path], ignored_properties=['user', 'credit.name'])
        self.assertEqual(
            list(json_schema.get_keys_from_json_schema(schema)),
            [k for k in DOCS_KEYS if not k.startswith('user') and k != 'credit.name'],
        )

    def test_get_keys_from_files(self):
        path = self.write_json_documents('keys.jsonl', DOCS)
        self.assertEqual(json_schema.get_keys_from_files(path), set(DOCS_KEYS))
        self.assertEqual(json_schema.get_keys_from_files([path]), set(DOCS_KEYS))


class TestJsonSchemaGraphs(TestCase):
    SCHEMA = json_schema.get_json_schema_from_objects([{'a': 1, 'user': {'name': 'x', 'roles': [{'id': 1}]}}])

    def test_property_names_with_dots_are_not_split(self):
        g = json_schema.json_schema_to_nx_digraph(json_schema.get_json_schema({'a.b': 1, 'a': {'b': 1}}))
        self.assertEqual({r'a\.b': 'a.b', 'a': 'a', 'a.b': 'b'}, dict(g.nodes(data='label')))
        self.assertEqual([('a', 'a.b')], list(g.edges()))

    def test_property_names_are_escaped_in_dot(self):
        dot = json_schema.json_schema_to_dot(json_schema.get_json_schema({'say "hi"': 1, 'back\\slash': 1}))
        self.assertIn(r'"say \"hi\"" [label="say \"hi\""];', dot)
        self.assertIn(r'[label="back\\slash"];', dot)

    def test_json_schema_to_nx_digraph(self):
        g = json_schema.json_schema_to_nx_digraph(self.SCHEMA)
        self.assertEqual(dict(g.nodes(data='label')), {
            'a': 'a',
            'user': 'user',
            'user.name': 'name',
            'user.roles[]': 'roles[]',
            'user.roles[].id': 'id',
        })
        self.assertEqual(sorted(g.edges()), [
            ('user', 'user.name'),
            ('user', 'user.roles[]'),
            ('user.roles[]', 'user.roles[].id'),
        ])

    def test_json_schema_to_nx_digraph_includes_properties_under_any_of(self):
        g = json_schema.json_schema_to_nx_digraph(json_schema.get_json_schema_from_objects(DOCS))
        self.assertIn(('meta', 'meta.source'), g.edges())
        self.assertIn(('affected[]', 'affected[].product'), g.edges())

    def test_json_schema_to_dot(self):
        self.assertEqual(json_schema.json_schema_to_dot(self.SCHEMA, indent=2), '\n'.join([
            'digraph G {',
            '  rankdir=LR;',
            '  splines=polyline;',
            '  ranksep=0.75;',
            '  nodesep=0.15;',
            '  node [shape=box];',
            '  edge [color=blue, arrowhead=vee, headport=w, tailport=e];',
            '',
            '  "a" [label="a"];',
            '  "user" [label="user"];',
            '  "user.name" [label="name"];',
            '  "user.roles[]" [label="roles[]"];',
            '  "user.roles[].id" [label="id"];',
            '',
            '  "user" -> "user.name";',
            '  "user" -> "user.roles[]";',
            '  "user.roles[]" -> "user.roles[].id";',
            '',
            '}',
        ]))

    def test_json_schema_to_dot_default_indent(self):
        dot = json_schema.json_schema_to_dot(self.SCHEMA)
        self.assertIn('\n' + ' ' * json_schema.DEFAULT_DOT_INDENT + 'rankdir=LR;', dot)

    def test_json_schema_to_dot_lists_parents_before_children(self):
        lines = json_schema.json_schema_to_dot(json_schema.get_json_schema_from_objects(DOCS)).splitlines()
        nodes = [line.strip().split(' ')[0].strip('"') for line in lines if '[label=' in line]
        for node in nodes:
            if '.' in node:
                parent = node.rsplit('.', 1)[0]
                self.assertLess(nodes.index(parent), nodes.index(node))

    def test_unsupported_image_format_raises(self):
        with self.assertRaises(ValueError):
            json_schema.json_schema_to_image(self.SCHEMA, 'jpg')
        with self.assertRaises(ValueError):
            json_schema.json_schema_to_image_file(self.SCHEMA, os.path.join(tempfile.gettempdir(), 'schema.jpg'))

    @skipUnless(shutil.which('dot'), 'Graphviz is not installed')
    def test_json_schema_to_image(self):
        self.assertTrue(json_schema.json_schema_to_image(self.SCHEMA, 'png').startswith(b'\x89PNG'))
        self.assertIn(b'<svg', json_schema.json_schema_to_image(self.SCHEMA, 'svg'))


class TestJsonSchemaFiles(TestCase):
    SCHEMA = TestJsonSchemaGraphs.SCHEMA

    def setUp(self):
        self.tempdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tempdir)

    def test_json_schema_to_dot_file(self):
        path = os.path.join(self.tempdir, 'schema.dot')
        json_schema.json_schema_to_dot_file(self.SCHEMA, path, indent=2)
        with open(path) as f:
            self.assertEqual(f.read(), json_schema.json_schema_to_dot(self.SCHEMA, indent=2))

    @skipUnless(shutil.which('dot'), 'Graphviz is not installed')
    def test_json_schema_to_image_file(self):
        for ext, magic in [('png', b'\x89PNG'), ('svg', b'<?xml')]:
            with self.subTest(ext=ext):
                path = os.path.join(self.tempdir, f'schema.{ext}')
                json_schema.json_schema_to_image_file(self.SCHEMA, path)
                with open(path, 'rb') as f:
                    self.assertTrue(f.read().startswith(magic))

    @skipUnless(shutil.which('dot'), 'Graphviz is not installed')
    def test_svg_images_are_not_cropped(self):
        path = os.path.join(self.tempdir, 'schema.svg')
        json_schema.json_schema_to_image_file(self.SCHEMA, path)
        with open(path) as f:
            self.assertIn('scale(1 1)', f.read())
        self.assertIn(b'scale(1 1)', json_schema.json_schema_to_image(self.SCHEMA, 'svg'))

    @skipUnless(os.name == 'posix', 'Uses a shell script in place of Graphviz')
    def test_json_schema_to_image_file_discards_graphviz_stdout(self):
        """
        Graphviz writes the image to stdout if it's interrupted (e.g. CTRL+C), which would end up in the terminal.
        """
        with tempfile.TemporaryDirectory() as directory:
            dot = os.path.join(directory, 'dot')
            with open(dot, 'w') as f:
                f.write('#!/bin/sh\necho binary-data\n')
            os.chmod(dot, 0o755)

            code = f"from hodgepodge import json_schema; json_schema.json_schema_to_image_file({self.SCHEMA!r}, 'schema.png')"
            env = {**os.environ, 'PATH': directory + os.pathsep + os.environ['PATH']}
            p = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, check=True)
        self.assertEqual(b'', p.stdout)

    @skipUnless(shutil.which('dot'), 'Graphviz is not installed')
    def test_json_schema_to_image_file_raises_if_graphviz_fails(self):
        path = os.path.join(self.tempdir, 'missing-directory', 'schema.png')
        with self.assertRaises(subprocess.CalledProcessError):
            json_schema.json_schema_to_image_file(self.SCHEMA, path)


class TestGenerateCommand(TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tempdir)

    def _write(self, name: str, content: str) -> str:
        path = os.path.join(self.tempdir, name)
        with open(path, 'w') as f:
            f.write(content)
        return path

    def _generate(self, input_path: str, *args: str):
        return CliRunner().invoke(json_schema._main, ['generate', '-i', input_path, *args])

    def _read(self, path: str) -> bytes:
        with open(path, 'rb') as f:
            return f.read()

    def test_generate(self):
        path = self._write('a.json', '{"a": 1}')
        result = self._generate(os.path.join(self.tempdir, '*.json'))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(os.path.exists(path + '.json-schema.json'))

    def test_generate_fails_if_no_files_match(self):
        result = self._generate(os.path.join(self.tempdir, 'missing-*'))
        self.assertEqual(result.exit_code, 1)
        self.assertIn('No matching files found', result.output)

    def test_generate_fails_if_any_file_fails_but_processes_the_rest(self):
        self._write('bad.json', '{')
        good = self._write('good.json', '{"a": 1}')
        result = self._generate(self.tempdir)
        self.assertEqual(result.exit_code, 1)
        self.assertIn('Failed to process 1 of 2 files', result.output)
        self.assertTrue(os.path.exists(good + '.json-schema.json'))

    @skipUnless(shutil.which('dot'), 'Graphviz is not installed')
    def test_generate_overwrite(self):
        path = self._write('a.json', '{"a": 1}')
        outputs = [path + ext for ext in ('.json-schema.json', '.json-schema.dot', '.json-schema.dot.png', '.json-schema.dot.svg')]
        for args, overwritten in [((), True), (('--overwrite',), True), (('--no-overwrite',), False)]:
            with self.subTest(args=args):
                for output in outputs:
                    self._write(os.path.basename(output), 'old')
                result = self._generate(path, '--generate-all', *args)
                self.assertEqual(result.exit_code, 0, result.output)
                for output in outputs:
                    self.assertEqual(overwritten, self._read(output) != b'old', output)

    def test_generate_no_overwrite_writes_missing_files(self):
        path = self._write('a.json', '{"a": 1}')
        self._write('a.json.json-schema.json', 'old')
        result = self._generate(path, '--generate-json-schema-file', '--generate-dot-file', '--no-overwrite')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(b'old', self._read(path + '.json-schema.json'))
        self.assertIn(b'digraph', self._read(path + '.json-schema.dot'))

    def test_generate_does_not_leave_partial_files_on_failure(self):
        def fail(schema, output_file):
            with open(output_file, 'w') as f:
                f.write('partial')
            raise OSError('disk full')

        path = self._write('a.json', '{"a": 1}')
        with mock.patch.object(json_schema, 'json_schema_to_dot_file', fail):
            result = self._generate(path, '--generate-dot-file')
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(['a.json'], os.listdir(self.tempdir))

    def test_generate_json_schema_views_of_file_returns_written_files(self):
        path = self._write('a.json', '{"a": 1}')
        self._write('a.json.json-schema.json', 'old')
        for expected in [[path + '.json-schema.dot'], []]:
            written = json_schema.generate_json_schema_views_of_file(
                path, generate_json_schema_file=True, generate_dot_file=True, overwrite=False, quiet=True)
            self.assertEqual(expected, written)
