import json
import os
import shutil
import tempfile
from unittest import TestCase

from hodgepodge import stix

OBJECTS = [
    {'type': 'attack-pattern', 'id': 'attack-pattern--1', 'name': 'b'},
    {'type': 'attack-pattern', 'id': 'attack-pattern--2', 'name': 'a'},
    {'type': 'attack-pattern', 'id': 'attack-pattern--3', 'name': 'revoked', 'revoked': True},
    {'type': 'attack-pattern', 'id': 'attack-pattern--4', 'name': 'deprecated', 'x_mitre_deprecated': True},
    {'type': 'marking-definition', 'id': 'marking-definition--1', 'name': 'TLP:WHITE'},
    {'type': 'marking-definition', 'id': 'marking-definition--2'},
]


class TestExpandBundleFile(TestCase):
    def setUp(self):
        self.tempdir = tempfile.mkdtemp()
        self.input_file = os.path.join(self.tempdir, 'input.json')
        stix.new_bundle_file(self.input_file, OBJECTS)
        self.output_dir = os.path.join(self.tempdir, 'output')

    def tearDown(self):
        shutil.rmtree(self.tempdir)

    def read_json_file(self, *parts: str) -> dict:
        with open(os.path.join(self.output_dir, *parts)) as f:
            return json.load(f)

    def test_top_level_file_is_a_bundle(self):
        stix.expand_bundle_file(self.input_file, self.output_dir)
        bundle = self.read_json_file(stix.DEFAULT_STIX_BUNDLE_FILENAME)
        self.assertEqual(bundle['type'], 'bundle')
        self.assertEqual(
            [o['id'] for o in bundle['objects']],
            ['attack-pattern--2', 'attack-pattern--1', 'marking-definition--2', 'marking-definition--1'],
        )

    def test_revoked_and_deprecated_objects_are_excluded_by_default(self):
        objects = stix.expand_bundle_file(self.input_file, self.output_dir)
        self.assertEqual({o['id'] for o in objects}, {'attack-pattern--1', 'attack-pattern--2', 'marking-definition--1', 'marking-definition--2'})

    def test_revoked_and_deprecated_objects_can_be_included(self):
        objects = stix.expand_bundle_file(self.input_file, self.output_dir, include_revoked=True, include_deprecated=True)
        self.assertEqual(len(objects), len(OBJECTS))

    def test_one_bundle_per_type_and_per_object(self):
        stix.expand_bundle_file(self.input_file, self.output_dir)
        bundle = self.read_json_file('attack-pattern', stix.DEFAULT_STIX_BUNDLE_FILENAME)
        self.assertEqual([o['id'] for o in bundle['objects']], ['attack-pattern--2', 'attack-pattern--1'])

        bundle = self.read_json_file('marking-definition', 'marking-definition--2.json')
        self.assertEqual([o['id'] for o in bundle['objects']], ['marking-definition--2'])
